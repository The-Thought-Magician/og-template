"""The app's own use of alerts: once per key per hour, no user data, nothing slowed or broken."""

import asyncio
import logging
from collections.abc import AsyncIterator
from datetime import timedelta
from pathlib import Path

import httpx
import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
from sqlalchemy import select, text, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from test_jobs import FakeQueue

from app import alerts, worker
from app.alerts import Alerts
from app.config import Settings
from app.jobs import Services, message
from app.main import create_app
from app.models import AlertSent
from app.platforms import PlatformError
from app.platforms.alerts import Alert
from app.platforms.alerts.email import EmailAlerts
from app.platforms.queue import Received

ALERT = Alert(key="job:x", title="Title", text="Text")
Sessions = async_sessionmaker[AsyncSession]


class Fake:
    def __init__(self, error: Exception | None = None) -> None:
        self.raised: list[Alert] = []
        self.error = error
        self.gate: asyncio.Event | None = None

    async def raise_alert(self, alert: Alert) -> None:
        if self.gate:
            await self.gate.wait()
        if self.error:
            raise self.error
        self.raised.append(alert)


@pytest.fixture
async def sessions(app: FastAPI) -> Sessions:
    return app.state.sessions


@pytest.fixture
async def no_database() -> AsyncIterator[Sessions]:
    engine = create_async_engine("postgresql+psycopg://nobody:test-password@127.0.0.1:1/none")
    yield async_sessionmaker(engine)
    await engine.dispose()


async def test_one_alert_per_key_per_hour_across_processes(sessions: Sessions) -> None:
    first, second = Fake(), Fake()
    one, two = Alerts(first, sessions), Alerts(second, sessions)
    await one.send(ALERT)
    await one.send(ALERT)
    await two.send(ALERT)
    await two.send(Alert(key="job:y", title="Title", text="Text"))
    assert [a.key for a in first.raised] == ["job:x"]
    assert [a.key for a in second.raised] == ["job:y"]


async def test_the_key_is_free_again_after_an_hour(sessions: Sessions) -> None:
    fake = Fake()
    await Alerts(fake, sessions).send(ALERT)
    async with sessions.begin() as session:
        await session.execute(
            update(AlertSent).values(sent_at=AlertSent.sent_at - timedelta(minutes=61))
        )
    await Alerts(fake, sessions).send(ALERT)
    assert len(fake.raised) == 2


async def test_a_process_forgets_its_own_record_after_an_hour(
    sessions: Sessions, monkeypatch: pytest.MonkeyPatch
) -> None:
    fake = Fake()
    sender = Alerts(fake, sessions)
    await sender.send(ALERT)
    monkeypatch.setattr(alerts, "EVERY", timedelta(0))
    async with sessions.begin() as session:
        await session.execute(text("DELETE FROM alerts_sent"))
    await sender.send(ALERT)
    assert len(fake.raised) == 2


async def test_an_alert_still_goes_when_the_database_is_away(no_database: Sessions) -> None:
    fake = Fake()
    sender = Alerts(fake, no_database)
    await sender.send(ALERT)
    await sender.send(ALERT)
    assert len(fake.raised) == 1


@pytest.mark.parametrize(
    ("error", "said"),
    [
        (PlatformError("Fake", 500, "boom"), "Fake 500 boom"),
        (RuntimeError("private words"), "RuntimeError"),
    ],
)
async def test_a_failed_alert_is_logged_without_its_message_and_raises_nothing(
    error: Exception, said: str, sessions: Sessions, caplog: pytest.LogCaptureFixture
) -> None:
    await Alerts(Fake(error), sessions).send(ALERT)
    assert said in caplog.text
    assert "private words" not in caplog.text


async def test_a_platform_that_hangs_is_given_up(
    sessions: Sessions, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    monkeypatch.setattr(alerts, "TIMEOUT", 0.05)
    fake = Fake()
    fake.gate = asyncio.Event()
    await Alerts(fake, sessions).send(ALERT)
    assert "TimeoutError" in caplog.text


async def test_report_does_not_wait_and_drain_does(sessions: Sessions) -> None:
    fake = Fake()
    fake.gate = asyncio.Event()
    sender = Alerts(fake, sessions)
    sender.report(ALERT)
    assert fake.raised == []
    fake.gate.set()
    await sender.drain()
    assert fake.raised == [ALERT]
    await sender.drain()


def test_alerts_are_off_until_a_provider_is_named(settings: Settings) -> None:
    assert create_app(settings).state.alerts is None


def test_email_is_our_own_platform(settings: Settings, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("ALERTS_EMAIL_TO", "owner@example.com")
    monkeypatch.setenv("EMAIL_PROVIDER", "outbox")
    app = create_app(settings.model_copy(update={"alerts_provider": "email"}))
    assert isinstance(app.state.alerts.alerter, EmailAlerts)
    assert logging.getLogger("httpx").level == logging.WARNING


async def test_the_email_alert_is_written(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    from app.platforms import connect
    from app.platforms.alerts import Alerter

    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("ALERTS_EMAIL_TO", "owner@example.com")
    monkeypatch.setenv("EMAIL_PROVIDER", "outbox")
    async with httpx.AsyncClient() as http:
        await connect("alerts", "email", http, Alerter).raise_alert(ALERT)
    [written] = (tmp_path / "outbox").glob("*.eml")
    assert "Subject: [error] Title" in written.read_text()
    assert "Key: job:x" in written.read_text()


async def test_an_unhandled_api_error_is_reported_without_user_data(app: FastAPI) -> None:
    fake = Fake()
    app.state.alerts = Alerts(fake, app.state.sessions)

    @app.get("/api/boom/{item}")
    async def boom(item: str) -> None:
        raise ValueError(f"private {item}")

    transport = ASGITransport(app, raise_app_exceptions=False)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        response = await client.get("/api/boom/reader@example.com?token=abc")
    assert response.status_code == 500
    await app.state.alerts.drain()
    [alert] = fake.raised
    assert alert.key == "api:ValueError:/api/boom/{item}"
    assert alert.text == "GET /api/boom/{item} raised ValueError."


async def test_the_api_answers_the_same_when_alerts_are_off(app: FastAPI) -> None:
    @app.get("/api/boom")
    async def boom() -> None:
        raise ValueError("private")

    transport = ASGITransport(app, raise_app_exceptions=False)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        assert (await client.get("/api/boom")).status_code == 500


@pytest.mark.parametrize(
    ("name", "attempts", "expected"),
    [
        ("test-break", 4, []),
        ("test-break", 5, ["job:test-break"]),
        ("reader@example.com", 9, ["job:unknown"]),
    ],
)
async def test_a_job_that_failed_five_times_is_reported(
    name: str, attempts: int, expected: list[str], sessions: Sessions, settings: Settings
) -> None:
    fake = Fake()
    sender = Alerts(fake, sessions)
    queue = FakeQueue()
    taken = Received(message(name, {}), "1", attempts)
    async with httpx.AsyncClient() as http:
        await worker.perform(Services(sessions, http, settings, sender), queue, taken)
    await sender.drain()
    assert [a.key for a in fake.raised] == expected
    assert all("private" not in a.text and "@" not in a.text for a in fake.raised)
    assert queue.retried


async def test_the_record_is_one_row_per_key(sessions: Sessions) -> None:
    await Alerts(Fake(), sessions).send(ALERT)
    async with sessions() as session:
        assert list(await session.scalars(select(AlertSent.key))) == ["job:x"]
