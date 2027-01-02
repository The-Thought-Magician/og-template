"""The management calls of a queue on the database: peek, lock renewal, session state and the
session listing. Each call is sent as a client sends it, and the reply is read back. Nothing here
waits on the clock: a lock is read from the row the receiver wrote, and a listing is asked for
with the times the test has set."""

import asyncio
import contextlib
import uuid
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from app.cloud.bus import Delivery
from app.cloud.bus.codec import Message, decode_message, encode_message
from app.cloud.bus.management import (
    GET_STATE,
    LIST_SESSIONS,
    LISTING_SINCE_MS,
    LOCK_LOST,
    PEEK,
    RENEW,
    RENEW_SESSION,
    SET_STATE,
    Management,
)
from app.cloud.bus.nodes import CLOUD, DEFAULT_POLICY, Receiver, Sender
from app.config import Settings
from app.models import CloudFeed, CloudFeedMessage

ARGUMENT_ERROR = "com.microsoft:argument-error"
LOCK_LOST_CONDITION = "com.microsoft:message-lock-lost"
SESSION_LOST_CONDITION = "com.microsoft:session-lock-lost"
SESSION_STATE = b"cart"


@pytest.fixture
async def sessions(
    cloud_settings: Settings, tables: None
) -> AsyncIterator[async_sessionmaker[AsyncSession]]:
    engine = create_async_engine(cloud_settings.database_url)
    yield async_sessionmaker(engine, expire_on_commit=False)
    await engine.dispose()


def watch(key: object) -> contextlib.AbstractContextManager[asyncio.Event]:
    return contextlib.nullcontext(asyncio.Event())


def unique(prefix: str) -> str:
    return f"{prefix}{uuid.uuid4().hex[:10]}"


def encoded(value: str, **properties: Any) -> bytes:
    return encode_message(Message(properties=properties, value=value))


async def make_queue(sessions: async_sessionmaker[AsyncSession]) -> int:
    async with sessions.begin() as db:
        feed = CloudFeed(cloud=CLOUD, scope="", name=unique("q"))
        db.add(feed)
        await db.flush()
        return feed.id


async def send(sessions: async_sessionmaker[AsyncSession], feed_id: int, raw: bytes) -> None:
    await Sender(sessions, feed_id=feed_id).send(raw, settled=False)


async def lock_one(sessions: async_sessionmaker[AsyncSession], feed_id: int) -> uuid.UUID:
    """Takes the first message, as a receiver does, and returns the lock it holds."""
    receiver = Receiver(sessions, watch, feed_id, None, DEFAULT_POLICY)
    delivery: list[Delivery] = await receiver.poll(1)
    assert len(delivery) == 1
    async with sessions.begin() as db:
        found = await db.execute(
            select(CloudFeedMessage).where(CloudFeedMessage.feed_id == feed_id)
        )
        receipt = found.scalars().one().receipt
    assert receipt is not None
    return receipt


async def call(
    sessions: async_sessionmaker[AsyncSession],
    feed_id: int,
    operation: str,
    body: dict[str, Any],
) -> Message:
    request = Message(application={"operation": operation}, value=body)
    return await Management(sessions, feed_id, None, DEFAULT_POLICY).request(request)


def status(reply: Message) -> int:
    return int(reply.application["statusCode"])


async def test_peek_lists_the_waiting_messages_and_takes_none(
    sessions: async_sessionmaker[AsyncSession],
) -> None:
    feed_id = await make_queue(sessions)
    await send(sessions, feed_id, encoded("one"))
    reply = await call(sessions, feed_id, PEEK, {"from-sequence-number": 0, "message-count": 5})
    assert status(reply) == 200
    peeked = reply.value["messages"]
    assert len(peeked) == 1
    assert decode_message(peeked[0]["message"]).value == "one"
    # A peek leaves the message for the next reader.
    assert await lock_one(sessions, feed_id)


async def test_peek_on_an_empty_queue_has_no_content(
    sessions: async_sessionmaker[AsyncSession],
) -> None:
    feed_id = await make_queue(sessions)
    reply = await call(sessions, feed_id, PEEK, {"from-sequence-number": 0, "message-count": 5})
    assert status(reply) == 204


async def test_peek_needs_a_sequence_and_a_count(
    sessions: async_sessionmaker[AsyncSession],
) -> None:
    feed_id = await make_queue(sessions)
    reply = await call(sessions, feed_id, PEEK, {"from-sequence-number": "x", "message-count": 1})
    assert status(reply) == 400
    assert reply.application["error-condition"] == ARGUMENT_ERROR


async def test_a_held_lock_is_renewed_and_gives_its_new_expiry(
    sessions: async_sessionmaker[AsyncSession],
) -> None:
    feed_id = await make_queue(sessions)
    await send(sessions, feed_id, encoded("one"))
    receipt = await lock_one(sessions, feed_id)
    reply = await call(sessions, feed_id, RENEW, {"lock-tokens": [str(receipt)]})
    assert status(reply) == 200
    assert len(reply.value["expirations"]) == 1
    assert isinstance(reply.value["expirations"][0], int)


async def test_a_lock_that_is_not_held_is_lost(
    sessions: async_sessionmaker[AsyncSession],
) -> None:
    feed_id = await make_queue(sessions)
    reply = await call(sessions, feed_id, RENEW, {"lock-tokens": [str(uuid.uuid4())]})
    assert status(reply) == LOCK_LOST
    assert reply.application["error-condition"] == LOCK_LOST_CONDITION


async def test_renewal_needs_a_list_of_lock_tokens(
    sessions: async_sessionmaker[AsyncSession],
) -> None:
    feed_id = await make_queue(sessions)
    reply = await call(sessions, feed_id, RENEW, {"lock-tokens": "not-a-list"})
    assert status(reply) == 400
    assert reply.application["error-condition"] == ARGUMENT_ERROR


async def test_a_session_lock_needs_text_for_its_id(
    sessions: async_sessionmaker[AsyncSession],
) -> None:
    feed_id = await make_queue(sessions)
    reply = await call(sessions, feed_id, RENEW_SESSION, {"session-id": 7})
    assert status(reply) == 400


async def test_a_session_lock_that_is_not_held_is_lost(
    sessions: async_sessionmaker[AsyncSession],
) -> None:
    feed_id = await make_queue(sessions)
    reply = await call(sessions, feed_id, RENEW_SESSION, {"session-id": "nobody"})
    assert status(reply) == LOCK_LOST
    assert reply.application["error-condition"] == SESSION_LOST_CONDITION


async def test_a_session_state_is_set_and_read_back(
    sessions: async_sessionmaker[AsyncSession],
) -> None:
    feed_id = await make_queue(sessions)
    unknown = await call(sessions, feed_id, GET_STATE, {"session-id": "s1"})
    assert status(unknown) == 200
    assert unknown.value == {"session-state": None}
    set_reply = await call(
        sessions, feed_id, SET_STATE, {"session-id": "s1", "session-state": SESSION_STATE}
    )
    assert status(set_reply) == 200
    got = await call(sessions, feed_id, GET_STATE, {"session-id": "s1"})
    assert got.value == {"session-state": SESSION_STATE}


async def test_a_session_state_call_needs_a_text_id(
    sessions: async_sessionmaker[AsyncSession],
) -> None:
    feed_id = await make_queue(sessions)
    got = await call(sessions, feed_id, GET_STATE, {"session-id": 1})
    assert status(got) == 400
    wrong_state = await call(
        sessions, feed_id, SET_STATE, {"session-id": "s1", "session-state": "text"}
    )
    assert status(wrong_state) == 400


async def test_the_session_listing_shows_sessions_with_a_state(
    sessions: async_sessionmaker[AsyncSession],
) -> None:
    feed_id = await make_queue(sessions)
    await call(sessions, feed_id, SET_STATE, {"session-id": "b-session", "session-state": b"x"})
    await call(sessions, feed_id, SET_STATE, {"session-id": "a-session", "session-state": b"x"})
    listed = await call(
        sessions,
        feed_id,
        LIST_SESSIONS,
        {"skip": 0, "top": 10, "last-updated-time": LISTING_SINCE_MS},
    )
    assert status(listed) == 200
    assert listed.value == {"sessions-ids": [b"a-session", b"b-session"]}
    page = await call(sessions, feed_id, LIST_SESSIONS, {"skip": 1, "top": 1})
    assert page.value == {"sessions-ids": [b"b-session"]}


async def test_the_session_listing_since_a_time_shows_what_changed_after_it(
    sessions: async_sessionmaker[AsyncSession],
) -> None:
    feed_id = await make_queue(sessions)
    await call(sessions, feed_id, SET_STATE, {"session-id": "s1", "session-state": b"x"})
    before = datetime.now(UTC) - timedelta(hours=1)
    since_before = int(before.timestamp() * 1000)
    since_after = int((datetime.now(UTC) + timedelta(hours=1)).timestamp() * 1000)
    shown = await call(
        sessions, feed_id, LIST_SESSIONS, {"skip": 0, "top": 10, "last-updated-time": since_before}
    )
    assert shown.value == {"sessions-ids": [b"s1"]}
    hidden = await call(
        sessions, feed_id, LIST_SESSIONS, {"skip": 0, "top": 10, "last-updated-time": since_after}
    )
    assert hidden.value == {"sessions-ids": []}


@pytest.mark.parametrize(
    "body",
    [
        pytest.param({"skip": "0", "top": 1}, id="skip-not-a-number"),
        pytest.param({"skip": -1, "top": 1}, id="negative-skip"),
        pytest.param({"skip": 0, "top": 0}, id="top-below-one"),
        pytest.param({"skip": 0, "top": 1, "last-updated-time": -5}, id="negative-time"),
        pytest.param({"skip": 0, "top": 1, "last-updated-time": "soon"}, id="time-not-a-number"),
    ],
)
async def test_the_session_listing_rejects_bad_arguments(
    sessions: async_sessionmaker[AsyncSession], body: dict[str, Any]
) -> None:
    feed_id = await make_queue(sessions)
    reply = await call(sessions, feed_id, LIST_SESSIONS, body)
    assert status(reply) == 400
    assert reply.application["error-condition"] == ARGUMENT_ERROR
