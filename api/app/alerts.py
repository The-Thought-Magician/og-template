"""Tells the owner that something broke: at most one alert per key per hour.

Alerts are off until ALERTS_PROVIDER is set. An alert holds no user data, and sending one never
raises or makes a request wait. See docs/operations.md.
"""

import asyncio
import logging
from datetime import UTC, datetime, timedelta

import httpx
from sqlalchemy import func
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.config import Settings
from app.models import AlertSent
from app.platforms import PlatformError, connect
from app.platforms.alerts import Alert, Alerter

log = logging.getLogger("app.alerts")
EVERY = timedelta(hours=1)
# Seconds for one alert, and for the database's part of it.
TIMEOUT = 10.0
CLAIM_TIMEOUT = 3.0


def describe(error: Exception) -> str:
    # Never an error's text: it can quote the data that caused it.
    if isinstance(error, PlatformError):
        return f"{error.platform} {error.http_status} {error.code}"
    return type(error).__name__


class Alerts:
    def __init__(self, alerter: Alerter, sessions: async_sessionmaker[AsyncSession]) -> None:
        self.alerter = alerter
        self._sessions = sessions
        # Spares the database during a storm of one error, and stands in when it is away.
        self._recent: dict[str, datetime] = {}
        self._running: set[asyncio.Task[None]] = set()

    def report(self, alert: Alert) -> None:
        """Send without waiting for it."""
        task = asyncio.create_task(self.send(alert))
        self._running.add(task)
        task.add_done_callback(self._running.discard)

    async def drain(self) -> None:
        """Wait for what was reported. Each send has its own time limit."""
        await asyncio.gather(*self._running)

    async def send(self, alert: Alert) -> None:
        now = datetime.now(UTC)
        if now - self._recent.get(alert.key, now - EVERY) < EVERY:
            return
        self._recent[alert.key] = now
        try:
            if await self._claim(alert.key):
                async with asyncio.timeout(TIMEOUT):
                    await self.alerter.raise_alert(alert)
        except Exception as error:
            log.error("alert %s not sent: %s", alert.key, describe(error))

    async def _claim(self, key: str) -> bool:
        """Whether this process is the one to send the key's alert this hour."""
        statement = (
            insert(AlertSent)
            .values(key=key)
            .on_conflict_do_update(
                index_elements=[AlertSent.key],
                set_={"sent_at": func.now()},
                where=AlertSent.sent_at < func.now() - EVERY,
            )
            .returning(AlertSent.key)
        )
        try:
            async with asyncio.timeout(CLAIM_TIMEOUT), self._sessions.begin() as session:
                return await session.scalar(statement) is not None
        except Exception as error:
            # A database that is away is when an alert matters most.
            log.warning("alert %s not recorded: %s", key, type(error).__name__)
            return True


def configured(
    settings: Settings, http: httpx.AsyncClient, sessions: async_sessionmaker[AsyncSession]
) -> Alerts | None:
    if not settings.alerts_provider:
        return None
    # httpx logs full addresses, and several alert addresses hold their key.
    logging.getLogger("httpx").setLevel(logging.WARNING)
    return Alerts(connect("alerts", settings.alerts_provider, http, Alerter), sessions)
