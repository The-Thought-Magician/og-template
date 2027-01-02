"""The sender: the mail and the signed pushes, the limits of a queue, the pause, the slots, the
deadline, the kept messages and seek, and the duplicate records. Nothing here starts the
background loop: each test calls the sender's step directly."""

import asyncio
from collections import Counter
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from typing import Any

import httpx
import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app import config
from app.cloud.server import create_app
from app.cloud.topics import duplicates, feeds, push
from app.models import CloudDuplicate, CloudFeed, CloudPush
from tests.reset import empty_tables

Sessions = async_sessionmaker[AsyncSession]
NOW = datetime(2027, 1, 1, 12, 0, tzinfo=UTC)
LEASE = timedelta(seconds=30)
RETAIN = timedelta(days=1)
ANSWERS = push.Answers(ok=((200, 299),), retry=((500, 599),))
RETRY = push.Retry(first=1, largest=1, attempts=2)


@pytest.fixture
async def sessions(tables: None, cloud_settings: config.Settings) -> AsyncIterator[Sessions]:
    """The sessions of a server that is not started: its loop does not run in these tests."""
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


async def settle() -> None:
    """Lets the pushes that were started run up to their first wait."""
    for _ in range(5):
        await asyncio.sleep(0)


async def make_feed(sessions: Sessions, settings: dict[str, Any], name: str = "q") -> int:
    async with sessions.begin() as session:
        feed = CloudFeed(cloud="google", scope="", name=name, settings=settings)
        session.add(feed)
        await session.flush()
        return feed.id


async def queue_email(
    sessions: Sessions,
    settings: config.Settings,
    to: str = "a@example.com",
    *,
    feed_id: int | None = None,
    deadline: float = 10.0,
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
            deadline=deadline,
        )
        return row.id


async def push_row(sessions: Sessions, push_id: int) -> CloudPush | None:
    async with sessions() as session:
        return await session.get(CloudPush, push_id)


def recording(sent: list[str]) -> push.Mailer:
    async def send(request: dict[str, Any], body: bytes) -> None:
        sent.append(f"{request['email']}:{body.decode()}")

    return send


def held(gate: asyncio.Event, started: list[str]) -> push.Mailer:
    """A mail sender that says it started, then waits for the gate."""

    async def send(request: dict[str, Any], body: bytes) -> None:
        started.append(str(request["email"]))
        await gate.wait()

    return send


async def pause(sessions: Sessions, feed_id: int, paused: bool) -> None:
    async with sessions.begin() as session:
        feed = await session.get(CloudFeed, feed_id)
        assert feed is not None
        await push.set_paused(session, feed, paused)


async def taking(sessions: Sessions, feed_id: int, now: datetime = NOW) -> list[feeds.Taken]:
    async with sessions.begin() as session:
        rows = await feeds.take(session, feed_id, feeds.Taking(lease=LEASE, limit=10), now)
        return [feeds.taken(row) for row in rows]


# Limits and retention -------------------------------------------------------------------------


def test_the_limits_come_from_the_queue_settings_and_bad_values_are_no_limit() -> None:
    assert push.limits({}) == push.Limits()
    got = push.limits({"max_per_second": 2.5, "max_concurrent": 3, "paused": True})
    assert got == push.Limits(per_second=2.5, burst=3, concurrent=3, paused=True)
    assert push.limits({"max_burst": 4}).burst == 4
    assert push.limits({"max_concurrent": 0.5}).concurrent == 1
    bad = {"max_per_second": True, "max_burst": 0, "max_concurrent": "x", "paused": "yes"}
    assert push.limits(bad) == push.Limits()


def test_retain_is_a_positive_number_of_seconds_or_none() -> None:
    def feed(settings: dict[str, Any]) -> CloudFeed:
        return CloudFeed(cloud="google", name="q", settings=settings)

    assert feeds.retain(feed({})) is None
    assert feeds.retain(feed({"retain_seconds": 90})) == timedelta(seconds=90)
    assert feeds.retain(feed({"retain_seconds": 0})) is None
    assert feeds.retain(feed({"retain_seconds": True})) is None
    assert feeds.retain(feed({"retain_seconds": "90"})) is None


async def test_a_kept_message_is_hidden_after_the_ack_and_comes_back_on_a_seek(
    sessions: Sessions,
) -> None:
    feed_id = await make_feed(sessions, {"retain_seconds": 3600})
    async with sessions.begin() as session:
        await feeds.put(session, feed_id, b"one", now=NOW, retention=RETAIN)
    (got,) = await taking(sessions, feed_id)
    async with sessions.begin() as session:
        assert await feeds.ack(session, feed_id, got.receipt, NOW) is True
        assert await feeds.ack(session, feed_id, got.receipt, NOW) is False
    assert await taking(sessions, feed_id) == []
    async with sessions.begin() as session:
        await feeds.seek(session, feed_id, NOW - timedelta(seconds=1), NOW)
    assert [again.body for again in await taking(sessions, feed_id)] == [b"one"]


async def test_a_seek_acknowledges_what_came_before_it_and_removes_it(
    sessions: Sessions,
) -> None:
    feed_id = await make_feed(sessions, {})
    async with sessions.begin() as session:
        await feeds.put(session, feed_id, b"old", now=NOW, retention=RETAIN)
        await feeds.put(session, feed_id, b"new", now=NOW + timedelta(seconds=10), retention=RETAIN)
    later = NOW + timedelta(seconds=20)
    async with sessions.begin() as session:
        await feeds.seek(session, feed_id, NOW + timedelta(seconds=5), later)
    assert [got.body for got in await taking(sessions, feed_id, later)] == [b"new"]


async def test_a_seek_on_a_missing_feed_changes_nothing(sessions: Sessions) -> None:
    async with sessions.begin() as session:
        await feeds.seek(session, 999_999, NOW, NOW)


# Duplicates -----------------------------------------------------------------------------------


async def test_a_dedup_id_is_seen_until_its_window_ends_and_per_owner(sessions: Sessions) -> None:
    until = NOW + timedelta(minutes=5)
    async with sessions.begin() as session:
        assert await duplicates.seen(session, "google", "topic:1", "d1", until, NOW) is False
    async with sessions.begin() as session:
        later = NOW + timedelta(seconds=1)
        assert await duplicates.seen(session, "google", "topic:1", "d1", until, later) is True
        assert await duplicates.seen(session, "google", "topic:2", "d1", until, later) is False
    async with sessions.begin() as session:
        after = NOW + timedelta(minutes=6)
        renew = until + timedelta(minutes=5)
        assert await duplicates.seen(session, "google", "topic:1", "d1", renew, after) is False
    async with sessions.begin() as session:
        await duplicates.expire(session, NOW + timedelta(minutes=20))
    async with sessions() as session:
        assert list((await session.execute(select(CloudDuplicate))).scalars()) == []


# Pushes ---------------------------------------------------------------------------------------


async def test_an_email_push_goes_through_the_mail_sender(
    sessions: Sessions, mail_on: config.Settings
) -> None:
    sent: list[str] = []
    push_id = await queue_email(sessions, mail_on)
    due = await push.tick(sessions, mail_on, NOW, recording(sent))
    assert sent == ["a@example.com:text"]
    assert await push_row(sessions, push_id) is None
    assert due is None


async def test_an_email_push_without_a_mail_sender_is_dead(
    sessions: Sessions, mail_on: config.Settings
) -> None:
    push_id = await queue_email(sessions, mail_on)
    await push.tick(sessions, mail_on, NOW)
    row = await push_row(sessions, push_id)
    assert row is not None
    assert (row.state, row.attempts) == ("dead", 1)


async def test_a_mail_sender_that_breaks_leaves_the_push_to_be_tried_again(
    sessions: Sessions, mail_on: config.Settings
) -> None:
    async def broken(request: dict[str, Any], body: bytes) -> None:
        raise RuntimeError("no mail today")

    push_id = await queue_email(sessions, mail_on)
    await push.tick(sessions, mail_on, NOW, broken)
    row = await push_row(sessions, push_id)
    assert row is not None
    assert (row.state, row.attempts, row.last_status) == ("waiting", 1, None)


async def test_the_mail_sender_is_none_when_email_pushes_are_off_or_no_provider_is_set(
    cloud_settings: config.Settings,
) -> None:
    async with httpx.AsyncClient() as http:
        assert push.mailer_for(cloud_settings, http) is None
        no_provider = cloud_settings.model_copy(
            update={
                "cloud_topic_email": True,
                "email_provider": None,
                "web_origin": "https://app.example",
            }
        )
        assert push.mailer_for(no_provider, http) is None


async def test_a_signed_push_gets_its_token_when_it_is_sent(
    sessions: Sessions,
    cloud_settings: config.Settings,
    fake_https: dict[str, Any],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    seen: list[str] = []
    made: list[str] = []

    async def sign(
        session: AsyncSession,
        settings: config.Settings,
        request: dict[str, Any],
        url: str,
        now: datetime,
    ) -> dict[str, str]:
        made.append(url)
        return {"Authorization": "Bearer made-now"}

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request.headers["authorization"])
        return httpx.Response(200)

    monkeypatch.setitem(push.SIGNERS, "google", sign)
    fake_https["handler"] = handler
    url = "https://93.184.216.34/hook"
    async with sessions.begin() as session:
        row = await push.enqueue(
            session,
            cloud="google",
            request={"method": "POST", "url": url, "headers": {}, "oidc": {"email": "svc@x"}},
            body=b"hello",
            retry=RETRY,
            answers=ANSWERS,
            settings=cloud_settings,
            now=NOW,
        )
        push_id = row.id
    await push.tick(sessions, cloud_settings, NOW)
    assert (seen, made) == (["Bearer made-now"], [url])
    assert await push_row(sessions, push_id) is None


async def test_a_signed_push_without_a_signer_is_dead(
    sessions: Sessions, cloud_settings: config.Settings, fake_https: dict[str, Any]
) -> None:
    async with sessions.begin() as session:
        row = await push.enqueue(
            session,
            cloud="oracle",
            request={"method": "POST", "url": "https://93.184.216.34/h", "oidc": {"email": "x"}},
            body=b"hello",
            retry=RETRY,
            answers=ANSWERS,
            settings=cloud_settings,
            now=NOW,
        )
        push_id = row.id
    await push.tick(sessions, cloud_settings, NOW)
    got = await push_row(sessions, push_id)
    assert got is not None
    assert got.state == "dead"


async def test_a_try_that_runs_past_its_deadline_is_tried_again(
    sessions: Sessions, mail_on: config.Settings
) -> None:
    never = asyncio.Event()
    push_id = await queue_email(sessions, mail_on, deadline=1.0)
    await push.tick(sessions, mail_on, NOW, held(never, []))
    row = await push_row(sessions, push_id)
    assert row is not None
    assert (row.state, row.attempts, row.last_status) == ("waiting", 1, None)


async def test_four_pushes_go_to_one_address_at_once_and_the_rest_wait(
    sessions: Sessions, mail_on: config.Settings
) -> None:
    # More than one page of due pushes, so the pages go on from where the last one ended.
    for _ in range(55):
        await queue_email(sessions, mail_on)
    gate = asyncio.Event()
    started: list[str] = []
    sender = push.Sender(sessions, mail_on, held(gate, started))
    await sender.tick(NOW)
    await settle()
    assert len(started) == 4
    gate.set()
    await sender.tick(NOW, wait=True)
    assert len(started) == 55
    assert sender.per_address == Counter()


async def test_twenty_pushes_are_in_the_air_at_once(
    sessions: Sessions, mail_on: config.Settings
) -> None:
    for number in range(21):
        await queue_email(sessions, mail_on, f"user{number}@example.com")
    gate = asyncio.Event()
    started: list[str] = []
    sender = push.Sender(sessions, mail_on, held(gate, started))
    await sender.tick(NOW)
    await settle()
    assert len(started) == 20
    gate.set()
    await sender.tick(NOW, wait=True)
    assert len(started) == 21


async def test_a_queue_with_a_concurrency_limit_sends_one_at_a_time(
    sessions: Sessions, mail_on: config.Settings
) -> None:
    feed_id = await make_feed(sessions, {"max_concurrent": 1})
    await queue_email(sessions, mail_on, "one@example.com", feed_id=feed_id)
    await queue_email(sessions, mail_on, "two@example.com", feed_id=feed_id)
    gate = asyncio.Event()
    started: list[str] = []
    sender = push.Sender(sessions, mail_on, held(gate, started))
    await sender.tick(NOW)
    await settle()
    assert started == ["one@example.com"]
    gate.set()
    await sender.tick(NOW, wait=True)
    assert len(started) == 2


async def test_a_queue_with_a_rate_sends_one_push_per_token(
    sessions: Sessions, mail_on: config.Settings
) -> None:
    feed_id = await make_feed(sessions, {"max_per_second": 1})
    await queue_email(sessions, mail_on, "one@example.com", feed_id=feed_id)
    await queue_email(sessions, mail_on, "two@example.com", feed_id=feed_id)
    sent: list[str] = []
    sender = push.Sender(sessions, mail_on, recording(sent))
    await sender.tick(NOW, wait=True)
    assert sent == ["one@example.com:text"]
    assert await sender.tick(NOW) == NOW + timedelta(seconds=1)
    await sender.tick(NOW + timedelta(seconds=1), wait=True)
    assert len(sent) == 2


async def test_a_paused_queue_sends_nothing_until_it_resumes(
    sessions: Sessions, mail_on: config.Settings
) -> None:
    feed_id = await make_feed(sessions, {})
    await queue_email(sessions, mail_on, feed_id=feed_id)
    await pause(sessions, feed_id, True)
    sent: list[str] = []
    mailer = recording(sent)
    assert await push.tick(sessions, mail_on, NOW, mailer) is None
    assert sent == []
    await pause(sessions, feed_id, False)
    await push.tick(sessions, mail_on, NOW, mailer)
    assert sent == ["a@example.com:text"]


async def test_closing_the_sender_leaves_its_pushes_to_be_sent_again(
    sessions: Sessions, mail_on: config.Settings
) -> None:
    push_id = await queue_email(sessions, mail_on)
    gate = asyncio.Event()
    sender = push.Sender(sessions, mail_on, held(gate, []))
    await sender.tick(NOW)
    await settle()
    await sender.close()
    row = await push_row(sessions, push_id)
    assert row is not None
    assert (row.state, row.attempts) == ("waiting", 0)
    assert row.next_at > NOW
    assert sender.running == set()
    assert sender.per_address == Counter()


async def test_a_push_that_ends_wakes_the_loop(
    sessions: Sessions, mail_on: config.Settings
) -> None:
    woken: list[int] = []
    await queue_email(sessions, mail_on)
    sender = push.Sender(sessions, mail_on, recording([]), wake=lambda: woken.append(1))
    await sender.tick(NOW, wait=True)
    assert woken == [1]


async def test_the_module_step_waits_for_its_pushes(
    sessions: Sessions, mail_on: config.Settings
) -> None:
    sent: list[str] = []
    await queue_email(sessions, mail_on)
    await push.tick(sessions, mail_on, NOW, recording(sent))
    assert sent == ["a@example.com:text"]
