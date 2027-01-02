"""SQL services of the new cloud services: Amazon RDS and ElastiCache, Google Cloud SQL and
Memorystore, Azure Database for PostgreSQL and Azure Cache for Redis (and Managed Redis), and
Oracle's Autonomous Database and OCI Cache.

The request decides the part, as for the topic and secret services. Each part is one module here
with `matches(raw_path, query, headers)` and `serve(http, request_id, sessions, settings)`. The
parts are asked in turn, and the first one whose `matches` is true answers, so every `matches`
must be exact: a request that two parts could claim is a bug.

`settle_starting` is the one background step. It runs once at start, for the Google instances
that were starting when the server stopped. The other parts settle an instance when it is
described, so no loop waits in the background.
"""

import contextlib
import logging
from collections.abc import Mapping
from types import ModuleType

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from starlette.requests import Request as HttpRequest
from starlette.responses import Response

from app.cloud.call import Refused
from app.cloud.sql import amazon, azure, google, google_engine, oracle
from app.cloud.sql.tables_google import SqlInstance
from app.config import Settings

log = logging.getLogger("app.cloud")
Sessions = async_sessionmaker[AsyncSession]
PARTS: tuple[ModuleType, ...] = (amazon, google, azure, oracle)


def _part(raw_path: str, query: str, headers: Mapping[str, str]) -> ModuleType | None:
    return next((part for part in PARTS if part.matches(raw_path, query, headers)), None)


def claims(raw_path: str, query: str, headers: Mapping[str, str]) -> bool:
    """Whether the request is a call of one of the SQL services. Checked before the secrets."""
    return _part(raw_path, query, headers) is not None


async def serve(
    http: HttpRequest, request_id: str, sessions: Sessions, settings: Settings
) -> Response | None:
    """Answers one SQL call in the shape of the cloud it belongs to. Gives None only for a shared
    path that is not this part's call (Memorystore's locations); the server then asks the
    secrets."""
    raw_path = http.scope["raw_path"].decode("latin-1")
    query = http.scope["query_string"].decode("latin-1")
    part = _part(raw_path, query, http.headers)
    if part is None:
        raise ValueError("serve is only for SQL calls; check claims first.")
    return await part.serve(http, request_id, sessions, settings)


async def settle_starting(sessions: Sessions, settings: Settings) -> None:
    """Looks once at each Google instance that was starting, in one transaction. Each one is
    settled by its own rules (a restore finishes first). Off when containers are off."""
    async with sessions.begin() as session:
        rows = (
            await session.scalars(
                select(SqlInstance).where(SqlInstance.phase.in_(google_engine.STARTING))
            )
        ).all()
        for row in rows:
            # A row that cannot be settled now is looked at again when it is described.
            with contextlib.suppress(Refused):
                await google_engine.settle(session, settings, row)
    log.info("sql start: %d instance(s) looked at", len(rows))
