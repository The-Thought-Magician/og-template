"""Our own checker: the addresses are rows that the worker looks at. See app/uptime_check.py."""

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass

import httpx
from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine
from sqlalchemy.pool import NullPool

from app.models import UptimeCheck
from app.platforms import PlatformError, PlatformSettings
from app.platforms.uptime import Check, Monitor

PLATFORM = None
NAME = "Own checker"


class Settings(PlatformSettings):
    database_url: str


@dataclass(frozen=True)
class Database:
    url: str

    @asynccontextmanager
    async def _session(self) -> AsyncIterator[AsyncSession]:
        # No pool: a command makes one call and ends.
        engine = create_async_engine(self.url, poolclass=NullPool, hide_parameters=True)
        try:
            async with AsyncSession(engine) as session, session.begin():
                yield session
        finally:
            await engine.dispose()

    async def create(self, url: str, name: str) -> str:
        check = UptimeCheck(url=url, name=name)
        async with self._session() as session:
            session.add(check)
            await session.flush()
            return str(check.id)

    async def checks(self) -> list[Check]:
        async with self._session() as session:
            rows = await session.scalars(select(UptimeCheck).order_by(UptimeCheck.id))
            return [Check(str(row.id), row.url, row.name, row.up) for row in rows]

    async def remove(self, id: str) -> None:
        if id.isdecimal():
            async with self._session() as session:
                statement = delete(UptimeCheck).where(UptimeCheck.id == int(id))
                if await session.scalar(statement.returning(UptimeCheck.id)) is not None:
                    return
        raise PlatformError(NAME, code="not_found")


def connect(http: httpx.AsyncClient) -> Monitor:
    return Database(Settings.read().database_url)
