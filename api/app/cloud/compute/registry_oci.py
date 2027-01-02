"""The OCI distribution API under /v2/: the one data plane that Amazon, Google, Azure and Oracle
images all go through.

The server asks `claims` before the other calls. A path is ours when it is /v2 itself, the catalog,
or a path with a
blobs, manifests or tags segment; Cloud Tasks also uses /v2/projects/..., which has none of those
segments.
Each call needs a token (Basic or Bearer) from the cloud's own call, and the token's prefix limits
the names.
Every error is the spec's list of errors. See docs/cloud/compute-registry.md.
"""

import logging
import re
from dataclasses import replace
from datetime import UTC, datetime
from urllib.parse import parse_qs, unquote

from sqlalchemy.exc import DataError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from starlette.requests import Request as HttpRequest
from starlette.responses import Response

from app.cloud import auth
from app.cloud.call import Call, Refused, Request, body_of, headers_of
from app.cloud.compute import registry_tokens
from app.cloud.compute.registry_errors import Fault, oci_error
from app.cloud.compute.registry_oci_base import Ctx, empty, json_body
from app.cloud.compute.registry_oci_blobs import (
    blob_delete,
    blob_read,
    upload_cancel,
    upload_chunk,
    upload_end,
    upload_start,
    upload_status,
)
from app.cloud.compute.registry_oci_manifests import (
    catalog,
    manifest_delete,
    manifest_put,
    manifest_read,
    tags_list,
)
from app.cloud.compute.registry_tokens import ACTIONS, Grant
from app.cloud.compute.settings_registry import RegistrySettings, registry_settings
from app.cloud.topics.waiting import Watch
from app.config import Settings

log = logging.getLogger("app.cloud")
Sessions = async_sessionmaker[AsyncSession]
MARKS = ("/blobs/", "/manifests/", "/tags/list")
TAGS = re.compile(r"^/v2/(?P<name>.+)/tags/list/?$")
UPLOAD_NEW = re.compile(r"^/v2/(?P<name>.+)/blobs/uploads/?$")
UPLOAD = re.compile(r"^/v2/(?P<name>.+)/blobs/uploads/(?P<id>[^/]+)$")
BLOB = re.compile(r"^/v2/(?P<name>.+)/blobs/(?P<digest>sha256:[^/]+)$")
MANIFEST = re.compile(r"^/v2/(?P<name>.+)/manifests/(?P<ref>[^/]+)$")

# The spec's code for each kind of fault. A kind not named here is UNSUPPORTED.
OCI_CODES = {
    "name_invalid": "NAME_INVALID",
    "repo_unknown": "NAME_UNKNOWN",
    "blob_unknown": "BLOB_UNKNOWN",
    "upload_unknown": "BLOB_UPLOAD_UNKNOWN",
    "blob_upload_invalid": "BLOB_UPLOAD_INVALID",
    "digest_invalid": "DIGEST_INVALID",
    "manifest_unknown": "MANIFEST_UNKNOWN",
    "manifest_invalid": "MANIFEST_INVALID",
    "manifest_blob_unknown": "MANIFEST_BLOB_UNKNOWN",
    "tag_invalid": "TAG_INVALID",
    "tag_unknown": "MANIFEST_UNKNOWN",
    "size_invalid": "SIZE_INVALID",
    "denied": "DENIED",
    "tag_immutable": "DENIED",
    "unauthorized": "UNAUTHORIZED",
    "limit": "TOOMANYREQUESTS",
}


def claims(raw_path: str, query: str, headers: object) -> bool:
    """Whether the request is a call of the OCI data plane."""
    if raw_path in ("/v2", "/v2/", "/v2/_catalog"):
        return True
    return raw_path.startswith("/v2/") and any(mark in raw_path for mark in MARKS)


def render(fault: Fault, request_id: str) -> Response:
    """The spec's error list. A 401 tells the client which kind of login it needs."""
    headers: dict[str, str] = {}
    if fault.kind == "unauthorized":
        headers["WWW-Authenticate"] = 'Basic realm="registry"'
    code = OCI_CODES.get(fault.kind, "UNSUPPORTED")
    return json_body(oci_error(code, fault.message), fault.status, headers)


async def serve(
    http: HttpRequest,
    request_id: str,
    sessions: Sessions,
    settings: Settings,
    watch: Watch | None = None,
) -> Response:
    """Answers one data-plane call. Every error in it is a Fault, rolled back and rendered in the
    spec's form."""
    raw_path = http.scope["raw_path"].decode("latin-1")
    query = http.scope["query_string"].decode("latin-1")
    try:
        request = Request(
            method=http.method,
            raw_path=raw_path,
            query=query,
            headers=headers_of(http),
            body=await body_of(http),
            request_id=request_id,
        )
        async with sessions.begin() as session:
            call = Call(request, session, settings, datetime.now(UTC), sessions, watch)
            return await answer(call, registry_settings())
    except Fault as fault:
        return render(fault, request_id)
    except Refused as refused:
        return render(Fault("unsupported", refused.message, refused.status), request_id)
    except DataError:
        # Postgres takes no NUL character in a name or a value.
        return render(
            Fault("name_invalid", "A value holds a character that cannot be stored."), request_id
        )
    except Exception as error:
        # Only the type: a database error can quote a value.
        log.error("registry call failed: %s", type(error).__name__)
        return render(Fault("other", "The server failed. Try again.", 500), request_id)


async def answer(call: Call, cfg: RegistrySettings) -> Response:
    if not cfg.registry_enabled:
        raise Fault("other", "The image registry is off on this machine.", 404)
    grant = await _grant(call)
    ctx = Ctx(call.session, grant, cfg, call.now, cfg.registry_base_url)
    return await _dispatch(ctx, call.request)


async def _grant(call: Call) -> Grant:
    """The token's grant: ours first, then a Google access token that the Google sign-in accepts."""
    grant = await registry_tokens.find(call.session, call.request.headers, call.now)
    if grant is None:
        grant = await _google_grant(call)
    if grant is None:
        raise Fault("unauthorized", "Log in to the registry first.", 401)
    return grant


async def _google_grant(call: Call) -> Grant | None:
    """`docker login` with an access token passes it as the Basic password. The Google sign-in
    checks it."""
    token = registry_tokens.password_of(call.request.headers)
    if token is None:
        return None
    headers = {**call.request.headers, "authorization": f"Bearer {token}"}
    as_bearer = replace(call, request=replace(call.request, headers=headers))
    try:
        caller = await auth.google_caller(as_bearer, "artifactregistry")
    except Refused:
        return None
    if not caller.registry_prefix:
        return None
    return Grant(caller.key_id, "google", caller.registry_prefix, ACTIONS)


def _query(text: str) -> dict[str, str]:
    return {key: values[0] for key, values in parse_qs(text, keep_blank_values=True).items()}


async def _dispatch(ctx: Ctx, request: Request) -> Response:
    path = unquote(request.raw_path)
    method = request.method
    query = _query(request.query)
    if path in ("/v2", "/v2/") and method in ("GET", "HEAD"):
        return empty(200)
    if path in ("/v2/_catalog", "/v2/_catalog/") and method == "GET":
        return await catalog(ctx, query.get("n"), query.get("last"))
    if found := TAGS.match(path):
        if method == "GET":
            return await tags_list(ctx, found["name"], query.get("n"), query.get("last"))
    if found := UPLOAD_NEW.match(path):
        if method == "POST":
            return await upload_start(ctx, found["name"], request.body, query)
    if found := UPLOAD.match(path):
        return await _upload_route(ctx, request, found["name"], found["id"], query)
    if found := BLOB.match(path):
        return await _blob_route(ctx, request, found["name"], found["digest"])
    if found := MANIFEST.match(path):
        return await _manifest_route(ctx, request, found["name"], found["ref"])
    raise Fault("unsupported", "This route is not one the registry serves.", 404)


async def _upload_route(
    ctx: Ctx, request: Request, name: str, upload_id: str, query: dict[str, str]
) -> Response:
    if request.method == "PATCH":
        return await upload_chunk(
            ctx, name, upload_id, request.body, request.headers.get("content-range")
        )
    if request.method == "PUT":
        return await upload_end(ctx, name, upload_id, request.body, query.get("digest"))
    if request.method == "GET":
        return await upload_status(ctx, name, upload_id)
    if request.method == "DELETE":
        return await upload_cancel(ctx, name, upload_id)
    raise Fault("unsupported", "This method is not served on this route.", 405)


async def _blob_route(ctx: Ctx, request: Request, name: str, digest: str) -> Response:
    if request.method in ("GET", "HEAD"):
        return await blob_read(ctx, name, digest, with_body=request.method == "GET")
    if request.method == "DELETE":
        return await blob_delete(ctx, name, digest)
    raise Fault("unsupported", "This method is not served on this route.", 405)


async def _manifest_route(ctx: Ctx, request: Request, name: str, reference: str) -> Response:
    if request.method in ("GET", "HEAD"):
        return await manifest_read(ctx, name, reference, with_body=request.method == "GET")
    if request.method == "PUT":
        media = request.headers.get("content-type", "").split(";")[0].strip()
        return await manifest_put(ctx, name, reference, request.body, media)
    if request.method == "DELETE":
        return await manifest_delete(ctx, name, reference)
    raise Fault("unsupported", "This method is not served on this route.", 405)
