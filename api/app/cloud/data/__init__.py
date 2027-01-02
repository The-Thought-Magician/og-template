"""The data services of the cloud server: Amazon DynamoDB and its Streams, Google Firestore and
Bigtable, Azure Table Storage and Cosmos DB for NoSQL, and Oracle NoSQL. The request decides the
cloud, as for the secrets and topic calls.

Each cloud's part is one module here with `matches(raw_path, query, headers)`, `answer(call)`,
`render(refused, request_id)`, `INTERNAL` and `STORE`. The first part whose `matches` is true
answers the call, so each `matches` must be exact: no two parts may claim the same request.

`claims(raw_path, query, headers)` says whether a request is a data call, and `serve(...)` answers
it in the shape of the cloud. `sweep(session, now)` is the one background step, run by the server's
loop once per round. Only Amazon has background work (TTL, point-in-time history, stream and token
trimming); the other parts keep no state that needs a sweep.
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
from app.cloud.data import amazon, amazon_sweep, azure, google, oracle
from app.config import Settings

log = logging.getLogger("app.cloud")
Sessions = async_sessionmaker[AsyncSession]
PARTS: tuple[ModuleType, ...] = (amazon, google, azure, oracle)
__all__ = ["claims", "serve", "sweep"]


async def sweep(session: AsyncSession, now: datetime) -> None:
    """The background step of every data cloud, run in the server loop's transaction: Amazon's
    TTL, history and stream trims, and Google's TTL, snapshot, backup and table expiry."""
    await amazon_sweep.sweep(session, now)
    await google.sweep(session, now)


def _part(raw_path: str, query: str, headers: Mapping[str, str]) -> ModuleType | None:
    return next((part for part in PARTS if part.matches(raw_path, query, headers)), None)


def claims(raw_path: str, query: str, headers: Mapping[str, str]) -> bool:
    """Whether the request is a data call of one of the clouds above."""
    return _part(raw_path, query, headers) is not None


async def serve(
    http: HttpRequest, request_id: str, sessions: Sessions, settings: Settings
) -> Response | None:
    """Answers one data call in the shape of the cloud it belongs to. Gives None for a backup of our
    own region with no Host that names an API: the secrets part answers it."""
    raw_path = http.scope["raw_path"].decode("latin-1")
    query = http.scope["query_string"].decode("latin-1")
    part = _part(raw_path, query, http.headers)
    if part is None:
        raise ValueError("serve is only for data calls; check claims first.")
    if part is google and google.defers_to_secrets(raw_path, http.headers, settings.cloud_region):
        return None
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
            call = Call(request, session, settings, datetime.now(UTC))
            return await part.answer(call)
    except Refused as refused:
        return part.render(refused, request_id)
    except DataError:
        # Postgres takes no NUL character in a name or a value.
        return part.render(part.STORE, request_id)
    except Exception as error:
        # Only the type: a database error can quote a value.
        log.error("data call failed: %s", type(error).__name__)
        return part.render(part.INTERNAL, request_id)
