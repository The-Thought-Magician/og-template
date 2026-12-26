"""Our own checker, against the test database."""

import os
from collections.abc import AsyncIterator
from typing import cast

import httpx
import pytest
from sqlalchemy import delete
from sqlalchemy.ext.asyncio import AsyncEngine, async_sessionmaker, create_async_engine

from app.alerts import Alerts
from app.config import Settings
from app.jobs import Services
from app.models import UptimeCheck
from app.platforms import PlatformError
from app.platforms.alerts import Alert
from app.platforms.uptime import Check, database
from app.uptime_check import check_addresses

TEST_DATABASE_URL = os.environ["TEST_DATABASE_URL"]


class Reports:
    def __init__(self) -> None:
        self.sent: list[Alert] = []

    def report(self, alert: Alert) -> None:
        self.sent.append(alert)


@pytest.fixture
async def engine(tables: None) -> AsyncIterator[AsyncEngine]:
    engine = create_async_engine(TEST_DATABASE_URL)
    async with engine.begin() as connection:
        await connection.execute(delete(UptimeCheck))
    yield engine
    await engine.dispose()


@pytest.fixture
def monitor(monkeypatch: pytest.MonkeyPatch) -> database.Monitor:
    monkeypatch.setenv("DATABASE_URL", TEST_DATABASE_URL)
    return database.connect(httpx.AsyncClient())


async def test_checks_are_created_listed_and_removed(
    engine: AsyncEngine, monitor: database.Monitor
) -> None:
    id = await monitor.create("https://a.example", "shop")
    assert await monitor.checks() == [Check(id, "https://a.example", "shop", None)]
    await monitor.remove(id)
    assert await monitor.checks() == []
    for unknown in (id, "nothing"):
        with pytest.raises(PlatformError, match="Own checker"):
            await monitor.remove(unknown)


async def test_the_job_marks_each_address_and_alerts_for_a_failing_one(
    engine: AsyncEngine, monitor: database.Monitor, settings: Settings
) -> None:
    good = await monitor.create("https://good.example/", "good")
    bad = await monitor.create("https://bad.example/?key=test-key", "bad")

    def answer(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200 if request.url.host == "good.example" else 500)

    reports = Reports()
    async with httpx.AsyncClient(transport=httpx.MockTransport(answer)) as http:
        sessions = async_sessionmaker(engine)
        services = Services(sessions, http, settings, cast(Alerts, reports))
        await check_addresses(services, {})
        assert [check.up for check in await monitor.checks()] == [True, False]
        assert [alert.key for alert in reports.sent] == [f"uptime:{bad}"]
        assert "test-key" not in reports.sent[0].text
        await check_addresses(Services(sessions, http, settings), {})
    assert good != bad
