"""Faults found on a read-through of the sender and the Google parts: a slow or huge rate that
stopped the loop, a full address that held back the pushes behind it, Cloud Tasks' pause and
rate that the sender never saw, a token made at queue time, an unsigned Cloud Task that was
refused at send time, and the expiry of Pub/Sub subscriptions that the loop never ran.

Nothing here starts the server's loop: the background step is called once with a stopped
signal.
"""

from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from typing import Any, cast

import httpx
import pytest
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app import config
from app.cloud import server
from app.cloud.call import Call
from app.cloud.server import create_app
from app.cloud.topics import google_push, google_subs, google_tasks, push
from app.models import CloudFeed, CloudPush
from tests.reset import empty_tables

Sessions = async_sessionmaker[AsyncSession]
NOW = datetime(2027, 1, 1, 12, 0, tzinfo=UTC)
URL = "https://93.184.216.34/hook"
RETRY = push.Retry(first=1, largest=1, attempts=2)
ANSWERS = push.Answers(ok=((200, 299),), retry=((500, 599),))


@pytest.fixture
async def sessions(tables: None, cloud_settings: config.Settings) -> AsyncIterator[Sessions]:
    app = create_app(cloud_settings)
    async with app.state.sessions.begin() as session:
        await empty_tables(session)
    yield app.state.sessions


@pytest.fixture
def mail_on(cloud_settings: config.Settings) -> config.Settings:
    return cloud_settings.model_copy(update={"cloud_topic_email": True})


@pytest.fixture
def fake_https(monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    """Answers every web push with `handler(request)`, and makes no network call."""
    holder: dict[str, Any] = {"handler": lambda request: httpx.Response(200)}
    real = httpx.AsyncClient

    def factory(**kwargs: Any) -> httpx.AsyncClient:
        return real(transport=httpx.MockTransport(holder["handler"]), **kwargs)

    monkeypatch.setattr(push.httpx, "AsyncClient", factory)
    return holder


async def make_feed(sessions: Sessions, settings: dict[str, Any], name: str = "q") -> int:
    async with sessions.begin() as session:
        feed = CloudFeed(cloud="google", scope="", name=name, settings=settings)
        session.add(feed)
        await session.flush()
        return feed.id


async def queue_email(
    sessions: Sessions, settings: config.Settings, to: str, feed_id: int | None = None
) -> int:
    async with sessions.begin() as session:
        row = await push.enqueue(
            session,
            cloud="amazon",
            request={"email": to, "subject": "Hello"},
            body=b"text",
            retry=RETRY,
            answers=ANSWERS,
            settings=settings,
            now=NOW,
            feed_id=feed_id,
        )
        return row.id


async def push_row(sessions: Sessions, push_id: int) -> CloudPush | None:
    async with sessions() as session:
        return await session.get(CloudPush, push_id)


def recording(sent: list[str]) -> push.Mailer:
    async def send(request: dict[str, Any], body: bytes) -> None:
        sent.append(f"{request['email']}:{body.decode()}")

    return send


def test_an_infinite_or_huge_limit_is_no_limit() -> None:
    # Python's json reads 1e400 as inf, and a huge int does not fit a float.
    assert push.limits({"max_per_second": float("inf")}).per_second is None
    assert push.limits({"max_per_second": float("nan")}).per_second is None
    assert push.limits({"max_per_second": 10**400}).per_second is None


async def test_a_very_slow_rate_waits_a_capped_time_and_does_not_stop_the_sender(
    sessions: Sessions, mail_on: config.Settings
) -> None:
    feed_id = await make_feed(sessions, {"max_per_second": 1e-300})
    await queue_email(sessions, mail_on, "one@example.com", feed_id)
    await queue_email(sessions, mail_on, "two@example.com", feed_id)
    sent: list[str] = []
    sender = push.Sender(sessions, mail_on, recording(sent))
    # Before the cap, the wait overflowed the time, the claim failed, and no push went again.
    due = await sender.tick(NOW, wait=True)
    assert sent == ["one@example.com:text"]
    assert due == NOW + timedelta(seconds=push.LONGEST)


async def test_a_full_address_does_not_hold_up_the_pushes_behind_it(
    sessions: Sessions, mail_on: config.Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(push, "PER_ADDRESS", 1)
    monkeypatch.setattr(push, "PAGE", 2)
    monkeypatch.setattr(push, "PAGES", 2)
    for to in ["a@example.com"] * 4:
        await queue_email(sessions, mail_on, to)
    other = await queue_email(sessions, mail_on, "b@example.com")
    sender = push.Sender(sessions, mail_on, recording([]))
    # One round: the first push of a@ goes, the rest of a@ are left out of the pages, and b@
    # is reached. The push is leased, so its time moves past now.
    await sender.tick(NOW)
    await sender.close()
    row = await push_row(sessions, other)
    assert row is not None
    assert row.next_at > NOW


async def test_a_push_with_no_oidc_is_sent_and_needs_no_signer(
    sessions: Sessions, cloud_settings: config.Settings, fake_https: dict[str, Any]
) -> None:
    seen: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request.url.path)
        return httpx.Response(200)

    fake_https["handler"] = handler
    async with sessions.begin() as session:
        row = await push.enqueue(
            session,
            cloud="google",
            request={"method": "POST", "url": URL, "headers": {}, "oidc": None},
            body=b"hello",
            retry=RETRY,
            answers=ANSWERS,
            settings=cloud_settings,
            now=NOW,
        )
        push_id = row.id
    await push.tick(sessions, cloud_settings, NOW)
    assert seen == ["/hook"]
    assert await push_row(sessions, push_id) is None


async def test_the_google_signer_is_the_sender_signer_and_makes_a_bearer_token(
    sessions: Sessions, cloud_settings: config.Settings
) -> None:
    assert push.SIGNERS["google"] is google_push.signer
    async with sessions.begin() as session:
        headers = await google_push.signer(
            session,
            cloud_settings,
            {"oidc": {"email": "svc@example.com", "audience": ""}},
            URL,
            NOW,
        )
    assert list(headers) == ["Authorization"]
    assert headers["Authorization"].startswith("Bearer ")


async def test_pausing_a_cloud_tasks_queue_holds_its_pushes(
    sessions: Sessions, mail_on: config.Settings
) -> None:
    scope = google_tasks._scope("p1", "us-east-1")
    async with sessions.begin() as session:
        feed = CloudFeed(
            cloud="google", scope=scope, name="q", settings=google_tasks._default_settings()
        )
        session.add(feed)
        await session.flush()
        feed_id = feed.id
    await queue_email(sessions, mail_on, "a@example.com", feed_id)
    async with sessions.begin() as session:
        call = cast(Call, SimpleNamespace(session=session, settings=mail_on, now=NOW))
        body = await google_tasks.set_state(call, "p1", "us-east-1", "q", "paused")
    assert body["state"] == "PAUSED"
    sent: list[str] = []
    assert await push.tick(sessions, mail_on, NOW, recording(sent)) is None
    assert sent == []
    async with sessions.begin() as session:
        call = cast(Call, SimpleNamespace(session=session, settings=mail_on, now=NOW))
        await google_tasks.set_state(call, "p1", "us-east-1", "q", "running")
    await push.tick(sessions, mail_on, NOW, recording(sent))
    assert sent == ["a@example.com:text"]


def test_the_cloud_tasks_rate_is_the_rate_the_sender_uses() -> None:
    settings = google_tasks._queue_settings(
        {"rateLimits": {"maxDispatchesPerSecond": 2, "maxConcurrentDispatches": 3}},
        google_tasks._default_settings(),
    )
    assert push.limits(settings) == push.Limits(per_second=2.0, burst=2, concurrent=3)


async def test_the_loop_ends_expired_pubsub_subscriptions_and_snapshots(
    sessions: Sessions, cloud_settings: config.Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    ran: list[datetime] = []

    async def expire_due(session: AsyncSession, now: datetime) -> None:
        ran.append(now)

    # The loop's list of removals holds the function itself, so the list is changed, not the module.
    swept = tuple(
        expire_due if sweep is google_subs.expire_due else sweep for sweep in server.SWEEPS
    )
    monkeypatch.setattr(server, "SWEEPS", swept)
    signals = server.Signals()

    class Pushes:
        async def tick(self, now: datetime) -> None:
            # Ends the loop after this round, which is the one that expires.
            signals.stop()

    await server.background(sessions, cloud_settings, signals, cast(push.Sender, Pushes()))
    assert len(ran) == 1
