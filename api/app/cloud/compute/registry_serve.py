"""The entry point of the image registries, as the server calls it: `claims` first, then `serve`.

The OCI data plane under /v2/ is answered by registry_oci.py, which renders its own errors. The two
cloud calls,
Amazon ECR's JSON and Google Artifact Registry's REST, are answered by their modules, which render
their own errors.
Each call is one transaction, rolled back on any refusal.
"""

import logging
from collections.abc import Mapping
from datetime import UTC, datetime
from types import ModuleType

from sqlalchemy.exc import DataError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from starlette.requests import Request as HttpRequest
from starlette.responses import Response

from app.cloud.call import Call, Refused, Request, body_of, headers_of
from app.cloud.compute import amazon_registry, google_registry, registry_oci
from app.cloud.topics.waiting import Watch
from app.config import Settings

log = logging.getLogger("app.cloud")
Sessions = async_sessionmaker[AsyncSession]
CLOUDS: tuple[ModuleType, ...] = (amazon_registry, google_registry)


def _cloud(raw_path: str, query: str, headers: Mapping[str, str]) -> ModuleType | None:
    return next((cloud for cloud in CLOUDS if cloud.matches(raw_path, query, headers)), None)


def claims(raw_path: str, query: str, headers: Mapping[str, str]) -> bool:
    """Whether the request is a call of an image registry: the data plane, or a cloud's own call."""
    return (
        registry_oci.claims(raw_path, query, headers)
        or _cloud(raw_path, query, headers) is not None
    )


async def serve(
    http: HttpRequest,
    request_id: str,
    sessions: Sessions,
    settings: Settings,
    watch: Watch | None = None,
) -> Response:
    """Answers one registry call in the shape its own cloud uses."""
    raw_path = http.scope["raw_path"].decode("latin-1")
    query = http.scope["query_string"].decode("latin-1")
    if registry_oci.claims(raw_path, query, http.headers):
        return await registry_oci.serve(http, request_id, sessions, settings, watch)
    cloud = _cloud(raw_path, query, http.headers)
    if cloud is None:
        raise ValueError("serve is only for registry calls; check claims first.")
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
            return await cloud.answer(call)
    except Refused as refused:
        return cloud.render(refused, request_id)
    except DataError:
        # Postgres takes no NUL character in a name or a value.
        return cloud.render(cloud.STORE, request_id)
    except Exception as error:
        # Only the type: a database error can quote a value.
        log.error("registry call failed: %s", type(error).__name__)
        return cloud.render(cloud.INTERNAL, request_id)
