"""The secrets calls of Amazon, Google, Azure and Oracle, on the same server and port.

The request decides the cloud: `X-Amz-Target: secretsmanager.*` is Amazon; `/v1/projects/` and
`/google/token` are Google; `/secrets`, `/deletedsecrets` and the Entra token and configuration
addresses are Azure; `/20180608/` and `/20190301/` are Oracle.

Handler interface, for each cloud module in this package (the request and the call are in
app/cloud/call.py):

- `matches(raw_path, headers) -> bool`: is this request the cloud's.
- `async answer(call: Call) -> Response`: checks the caller with `auth.<cloud>_caller(call)`,
  then does the operation in `call.session`, which is one transaction. Raise `Refused(code,
  message, status)` to refuse; the transaction is then undone.
- `render(refused, request_id) -> Response`: the cloud's own error body and headers.
- `INTERNAL` and `STORE`: the refusals sent for a crash and for a value Postgres cannot store.

Example, for a handler that only checks the caller for now:

    async def answer(call: Call) -> Response:
        await auth.amazon_caller(call)  # raises Refused(...) when the signature is wrong
        raise Refused("InvalidAction", "This Secrets Manager operation is not built yet.")
"""

import logging
from collections.abc import Mapping
from datetime import UTC, datetime
from types import ModuleType

from sqlalchemy.exc import DataError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from starlette.requests import Request as HttpRequest
from starlette.responses import Response

from app.cloud.call import Call, Refused, Request
from app.cloud.secrets import aws, azure, google, oracle
from app.config import Settings

log = logging.getLogger("app.cloud")
Sessions = async_sessionmaker[AsyncSession]
CLOUDS: tuple[ModuleType, ...] = (aws, google, azure, oracle)
# The largest request body, as for the queue server.
MAX_BODY = 8 * 1024 * 1024


async def purge_versions(session: AsyncSession, now: datetime) -> None:
    """Run by the background loop: each cloud that keeps its own version timing destroys its
    versions whose time has come. Whole secrets are removed by the base purge."""
    for cloud in CLOUDS:
        purge = getattr(cloud, "purge_versions", None)
        if purge is not None:
            await purge(session, now)


def _cloud(raw_path: str, headers: Mapping[str, str]) -> ModuleType | None:
    return next((cloud for cloud in CLOUDS if cloud.matches(raw_path, headers)), None)


def claims(raw_path: str, headers: Mapping[str, str]) -> bool:
    """Whether the request is a secrets call of one of the four clouds."""
    return _cloud(raw_path, headers) is not None


async def _body(request: HttpRequest) -> bytes:
    body = bytearray()
    async for chunk in request.stream():
        body += chunk
        if len(body) > MAX_BODY:
            raise Refused("RequestEntityTooLarge", "The request is too large.", 413)
    return bytes(body)


def _headers(http: HttpRequest) -> dict[str, str]:
    """Lower-case names. A name sent twice is one header with both values, comma-joined as
    Amazon's signature reads it, so a signature that covered one value does not match."""
    headers: dict[str, str] = {}
    for name, value in http.headers.items():
        key = name.lower()
        headers[key] = f"{headers[key]},{value}" if key in headers else value
    return headers


async def serve(
    http: HttpRequest, request_id: str, sessions: Sessions, settings: Settings
) -> Response:
    """Answers one secrets call in the shape of the cloud it belongs to."""
    cloud = _cloud(http.scope["raw_path"].decode("latin-1"), http.headers)
    if cloud is None:
        raise ValueError("serve is only for secrets calls; check claims first.")
    try:
        request = Request(
            method=http.method,
            raw_path=http.scope["raw_path"].decode("latin-1"),
            query=http.scope["query_string"].decode("latin-1"),
            headers=_headers(http),
            body=await _body(http),
            request_id=request_id,
        )
        async with sessions.begin() as session:
            return await cloud.answer(Call(request, session, settings, datetime.now(UTC)))
    except Refused as refused:
        return cloud.render(refused, request_id)
    except DataError:
        # Postgres takes no NUL character in a name or a value.
        return cloud.render(cloud.STORE, request_id)
    except Exception as error:
        # Only the type: a database error can quote a value.
        log.error("secrets call failed: %s", type(error).__name__)
        return cloud.render(cloud.INTERNAL, request_id)
