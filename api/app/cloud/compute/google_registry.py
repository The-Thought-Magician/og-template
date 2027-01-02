"""Google Artifact Registry in its REST JSON form, for Docker repositories:
`/v1/projects/.../repositories`.

A repository's name is PROJECT/REPO, which is also the start of its Docker image names, so a key's
prefix is matched
against that. The images, packages and tags are in google_registry_images.py. Other formats (Maven,
npm, apt and the
rest), virtual and remote repositories, cleanup policies, IAM, and uploads are refused with a plain
sentence.
Docker pushes and pulls go to the OCI data plane, which registry_oci.py serves.
"""

import json
import re
import uuid
from typing import Any
from urllib.parse import parse_qs, unquote

from starlette.responses import Response

from app.cloud import auth
from app.cloud.call import Call, Refused
from app.cloud.compute import google_registry_images as img
from app.cloud.compute import registry_store as store
from app.cloud.compute.google_registry_images import CLOUD, Where
from app.cloud.compute.registry_errors import Fault
from app.cloud.compute.registry_names import check_name
from app.cloud.compute.settings_registry import RegistrySettings, registry_settings

JSON_TYPE = "application/json"
OFF = "The image registry is off on this machine: set REGISTRY_ENABLED to true."
NOT_DOCKER = "Only Docker repositories are made here; other formats are refused."
INTERNAL = Refused("INTERNAL", "The server failed. Try again.", 500)
STORE = Refused("INVALID_ARGUMENT", "A value holds a character that cannot be stored.", 400)
ID = re.compile(r"^[a-z]([a-z0-9-]{0,61}[a-z0-9])?$")
BASE = r"^/v1/projects/(?P<project>[^/]+)/locations/(?P<location>[^/]+)"
REPOS = re.compile(BASE + r"/repositories$")
REPO = re.compile(BASE + r"/repositories/(?P<repo>[^/]+)$")
SUB = re.compile(
    BASE + r"/repositories/(?P<repo>[^/]+)/(?P<kind>dockerImages|packages)(?:/(?P<id>[^/]+))?$"
)
TAGS = re.compile(
    BASE + r"/repositories/(?P<repo>[^/]+)/packages/(?P<pkg>[^/]+)/tags(?:/(?P<tag>[^/]+))?$"
)
STATUS = {
    400: "INVALID_ARGUMENT",
    403: "PERMISSION_DENIED",
    404: "NOT_FOUND",
    409: "ALREADY_EXISTS",
    429: "RESOURCE_EXHAUSTED",
    500: "INTERNAL",
}


def matches(raw_path: str, query: str, headers: Any) -> bool:
    """Only the paths of repositories, images and tags. Secret Manager and Cloud Tasks use other
    resources."""
    return any(found.match(raw_path) for found in (REPOS, REPO, SUB, TAGS))


def render(refused: Refused, request_id: str) -> Response:
    """Google's error body: a code, a message and a status name."""
    body = {"error": {"code": refused.status, "message": refused.message, "status": refused.code}}
    return Response(
        json.dumps(body), refused.status, {"x-request-id": request_id}, media_type=JSON_TYPE
    )


def _refusal(fault: Fault) -> Refused:
    return Refused(STATUS.get(fault.status, "INTERNAL"), fault.message, fault.status)


def _query(text: str) -> dict[str, str]:
    return {key: values[0] for key, values in parse_qs(text, keep_blank_values=True).items()}


def _body(raw: bytes) -> dict[str, Any]:
    try:
        doc = json.loads(raw or b"{}")
    except ValueError:
        raise Fault("bad_query", "The body is not JSON.") from None
    if not isinstance(doc, dict):
        raise Fault("bad_query", "The body is not a JSON object.")
    return doc


async def answer(call: Call) -> Response:
    cfg = registry_settings()
    if not cfg.registry_enabled:
        raise Refused("FAILED_PRECONDITION", OFF, 400)
    caller = await auth.google_caller(
        call, "artifactregistry"
    )  # raises Refused when the token is wrong
    try:
        result = await _route(call, caller, cfg)
    except Fault as fault:
        raise _refusal(fault) from None
    return Response(json.dumps(result, separators=(",", ":")), media_type=JSON_TYPE)


async def _route(call: Call, caller: Any, cfg: RegistrySettings) -> dict[str, Any]:
    method, raw = call.request.method, call.request.raw_path
    query = _query(call.request.query)
    if found := REPOS.match(raw):
        where = _location(found)
        if method == "GET":
            return await repos_list(call, caller, cfg, found["project"], where.location, query)
        if method == "POST":
            return await repo_create(
                call, caller, cfg, found["project"], where.location, query, _body(call.request.body)
            )
    if found := REPO.match(raw):
        where = _where(found)
        if method == "GET":
            return repo_json(cfg, where, await img.docker_repo(call, caller, where))
        if method == "PATCH":
            return await repo_patch(call, caller, cfg, where, query, _body(call.request.body))
        if method == "DELETE":
            return await repo_delete(call, caller, where)
    if found := TAGS.match(raw):
        return await _tags_route(
            call, caller, cfg, _where(found), unquote(found["pkg"]), found["tag"], query
        )
    if found := SUB.match(raw):
        return await _sub_route(call, caller, cfg, _where(found), found["kind"], found["id"], query)
    raise Fault("unsupported", "This call is not one Artifact Registry serves here.", 404)


def _location(found: re.Match[str]) -> Where:
    return Where(found["project"], found["location"], "")


def _where(found: re.Match[str]) -> Where:
    return Where(found["project"], found["location"], unquote(found["repo"]))


def repo_json(cfg: RegistrySettings, where: Where, row: Any) -> dict[str, Any]:
    config = row.config or {}
    host = cfg.registry_base_url.split("://", 1)[1]
    return {
        "name": where.path,
        "format": "DOCKER",
        "mode": "STANDARD_REPOSITORY",
        "description": config.get("description", ""),
        "labels": config.get("labels", {}),
        "dockerConfig": {"immutableTags": bool(config.get("immutable_tags"))},
        "createTime": row.created_at.isoformat() if row.created_at else "",
        "updateTime": row.updated_at.isoformat() if row.updated_at else "",
        "registryUri": f"{host}/{where.name}",
    }


def _done(where: Where, response: dict[str, Any] | None = None) -> dict[str, Any]:
    """An operation that is already done, as the calls here finish at once."""
    name = f"projects/{where.project}/locations/{where.location}/operations/{uuid.uuid4()}"
    out: dict[str, Any] = {"name": name, "done": True}
    if response is not None:
        out["response"] = response
    return out


async def repo_create(
    call: Call,
    caller: Any,
    cfg: RegistrySettings,
    project: str,
    location: str,
    query: dict[str, str],
    body: dict[str, Any],
) -> dict[str, Any]:
    repo_id = query.get("repositoryId", "")
    if ID.match(repo_id) is None:
        raise Fault(
            "name_invalid",
            "The repositoryId is lowercase letters, digits and dashes, starting with a letter.",
        )
    if (
        body.get("format", "") != "DOCKER"
        or body.get("mode", "STANDARD_REPOSITORY") != "STANDARD_REPOSITORY"
    ):
        raise Fault("unsupported", NOT_DOCKER)
    where = Where(project, location, repo_id)
    name = check_name(where.name)
    if not caller.registry_prefix or not name.startswith(caller.registry_prefix):
        raise Fault(
            "denied", "This key may only make repositories whose name starts with its prefix.", 403
        )
    config = {
        "location": location,
        "format": "DOCKER",
        "description": str(body.get("description", "")),
        "labels": body.get("labels", {}) if isinstance(body.get("labels", {}), dict) else {},
        "immutable_tags": bool((body.get("dockerConfig") or {}).get("immutableTags", False)),
    }
    row = await store.create_repo(
        call.session, name, CLOUD, caller.key_id, config, cfg.registry_max_repos
    )
    return _done(where, repo_json(cfg, where, row))


async def repos_list(
    call: Call,
    caller: Any,
    cfg: RegistrySettings,
    project: str,
    location: str,
    query: dict[str, str],
) -> dict[str, Any]:
    """Docker repositories of one project and location. A page may be shorter than pageSize when
    other locations are in it."""
    if not caller.registry_prefix:
        return {"repositories": []}
    size = img._size(query)
    rows = await store.list_repos(
        call.session, CLOUD, caller.registry_prefix, query.get("pageToken", ""), size + 1
    )
    page = rows[:size]
    items = []
    for row in page:
        row_project, row_repo = row.name.split("/", 1)
        if row_project == project and row.config.get("location") == location:
            items.append(repo_json(cfg, Where(row_project, location, row_repo), row))
    out: dict[str, Any] = {"repositories": items}
    if len(rows) > size:
        out["nextPageToken"] = page[-1].name
    return out


async def repo_patch(
    call: Call,
    caller: Any,
    cfg: RegistrySettings,
    where: Where,
    query: dict[str, str],
    body: dict[str, Any],
) -> dict[str, Any]:
    row = await img.docker_repo(call, caller, where)
    fields = {field.strip() for field in query.get("updateMask", "").split(",") if field.strip()}
    allowed = {"description", "labels", "dockerConfig.immutableTags"}
    if not fields or not fields <= allowed:
        raise Fault(
            "bad_query",
            "updateMask names fields this machine changes: description, labels, "
            "dockerConfig.immutableTags.",
        )
    config = dict(row.config or {})
    if "description" in fields:
        config["description"] = str(body.get("description", ""))
    if "labels" in fields:
        config["labels"] = (
            body.get("labels", {}) if isinstance(body.get("labels", {}), dict) else {}
        )
    if "dockerConfig.immutableTags" in fields:
        config["immutable_tags"] = bool(
            (body.get("dockerConfig") or {}).get("immutableTags", False)
        )
    row.config = config
    await call.session.flush()
    await call.session.refresh(row)
    return _done(where, repo_json(cfg, where, row))


async def repo_delete(call: Call, caller: Any, where: Where) -> dict[str, Any]:
    row = await img.docker_repo(call, caller, where)
    await store.delete_repo(call.session, row, force=True)
    return _done(where)


async def _sub_route(
    call: Call,
    caller: Any,
    cfg: RegistrySettings,
    where: Where,
    kind: str,
    item: str | None,
    query: dict[str, str],
) -> dict[str, Any]:
    method = call.request.method
    if kind == "dockerImages":
        if method == "GET" and item is None:
            return await img.docker_images(call, caller, cfg, where, query)
        if method == "GET" and item is not None:
            return await img.docker_image_get(call, caller, cfg, where, item)
    if kind == "packages":
        image = unquote(item or "")
        if method == "GET" and item is None:
            return await img.packages_list(call, caller, cfg, where, query)
        if method == "GET" and item is not None:
            return await img.package_get(call, caller, cfg, where, image)
        if method == "DELETE" and item is not None:
            return await img.package_delete(call, caller, cfg, where, image)
    raise Fault("unsupported", "This method is not served on this route.", 405)


async def _tags_route(
    call: Call,
    caller: Any,
    cfg: RegistrySettings,
    where: Where,
    image: str,
    tag: str | None,
    query: dict[str, str],
) -> dict[str, Any]:
    method = call.request.method
    if tag is None and method == "GET":
        return await img.tags_list(call, caller, cfg, where, image, query)
    if tag is None and method == "POST":
        return await img.tag_create(
            call, caller, cfg, where, image, _body(call.request.body), query
        )
    if tag is not None and method == "GET":
        return await img.tag_get(call, caller, cfg, where, image, tag)
    if tag is not None and method == "PATCH":
        return await img.tag_patch(call, caller, cfg, where, image, tag, _body(call.request.body))
    if tag is not None and method == "DELETE":
        return await img.tag_delete(call, caller, cfg, where, image, tag)
    raise Fault("unsupported", "This method is not served on this route.", 405)
