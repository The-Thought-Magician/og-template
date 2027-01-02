"""The queue nodes' paths that the other node tests do not reach: a batch over the size limit is
refused, a take waits for the message that comes, a settlement changes nothing on a receive and
delete link or after the lock ran out, a held message that is gone is not settled, a deferral keeps
its changes, a dead letter with no dead letter feed is removed, a time to live is read from the
message and the entity, and the waits and the token end keep their times."""

from __future__ import annotations

import asyncio
import contextlib
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from typing import cast
from uuid import uuid4

import pytest
from sqlalchemy import delete, select, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from app.cloud.bus import ACCEPTED, Delivery, Link, Outcome
from app.cloud.bus.batch import MAX_BATCH_BYTES
from app.cloud.bus.codec import Message, encode_message
from app.cloud.bus.nodes import (
    DEFAULT_POLICY,
    DEFERRED_AT,
    LIMIT,
    MAX_TTL,
    NOT_FOUND,
    PROPERTY,
    REASON,
    UNAUTHORIZED,
    Policy,
    Receiver,
    Sender,
    _delay,
    _end_at,
    _wait,
    abandon,
    apply,
    dead_letter,
    defer,
    ttl_of,
)
from app.config import Settings
from app.models import CloudFeed, CloudFeedMessage

from .test_bus_fixes import watch
from .test_bus_management_calls import encoded, lock_one, send
from .test_bus_messages import make_feed


@pytest.fixture
async def sessions(
    cloud_settings: Settings, tables: None
) -> AsyncIterator[async_sessionmaker[AsyncSession]]:
    engine = create_async_engine(cloud_settings.database_url)
    yield async_sessionmaker(engine, expire_on_commit=False)
    await engine.dispose()


def unique(prefix: str) -> str:
    return f"{prefix}{uuid4().hex[:10]}"


async def rows_of(
    sessions: async_sessionmaker[AsyncSession], feed_id: int
) -> list[CloudFeedMessage]:
    async with sessions.begin() as db:
        found = await db.scalars(
            select(CloudFeedMessage).where(CloudFeedMessage.feed_id == feed_id)
        )
        return list(found.all())


class FakeLink:
    """Keeps what a link was asked to detach with."""

    def __init__(self) -> None:
        self.detached: list[tuple[str, str]] = []

    async def detach(self, condition: str, description: str) -> None:
        self.detached.append((condition, description))


async def test_a_batch_over_the_size_limit_is_refused_and_nothing_is_stored(
    sessions: async_sessionmaker[AsyncSession],
) -> None:
    feed_id, _ = await make_feed(sessions, unique("batch"))
    node = Sender(sessions, feed_id=feed_id, owner=unique("o"))
    outcome = await node.send_batch([b"x" * (MAX_BATCH_BYTES + 1)], False)
    assert outcome.state == "rejected"
    assert outcome.condition == LIMIT
    assert await rows_of(sessions, feed_id) == []


async def test_a_take_that_finds_nothing_waits_and_takes_the_message_that_comes(
    sessions: async_sessionmaker[AsyncSession],
) -> None:
    feed_id, _ = await make_feed(sessions, unique("wait"))
    event = asyncio.Event()
    receiver = Receiver(
        sessions, lambda key: contextlib.nullcontext(event), feed_id, None, DEFAULT_POLICY
    )
    waiting = asyncio.create_task(receiver.take(1))
    await asyncio.sleep(0.05)
    assert not waiting.done()
    await send(sessions, feed_id, encoded("one"))
    event.set()
    taken = await asyncio.wait_for(waiting, timeout=5)
    assert len(taken) == 1


async def test_a_settlement_on_a_receive_and_delete_link_changes_nothing(
    sessions: async_sessionmaker[AsyncSession],
) -> None:
    feed_id, _ = await make_feed(sessions, unique("rcv"))
    await send(sessions, feed_id, encoded("one"))
    receipt = await lock_one(sessions, feed_id)
    node = Receiver(sessions, watch, feed_id, None, Policy(settled=True))
    await node.settle(Delivery(tag=receipt.bytes_le, payload=b""), ACCEPTED)
    [row] = await rows_of(sessions, feed_id)
    assert row.acked_at is None


async def test_a_settlement_after_the_lock_ran_out_does_not_take_the_message(
    sessions: async_sessionmaker[AsyncSession],
) -> None:
    feed_id, _ = await make_feed(sessions, unique("ran"))
    await send(sessions, feed_id, encoded("one"))
    receipt = await lock_one(sessions, feed_id)
    async with sessions.begin() as db:
        await db.execute(
            update(CloudFeedMessage)
            .where(CloudFeedMessage.receipt == receipt)
            .values(visible_at=datetime.now(UTC) - timedelta(minutes=1))
        )
    node = Receiver(sessions, watch, feed_id, None, DEFAULT_POLICY)
    await node.settle(Delivery(tag=receipt.bytes_le, payload=b""), ACCEPTED)
    [row] = await rows_of(sessions, feed_id)
    assert row.acked_at is None


async def test_a_held_message_that_is_gone_is_not_abandoned_deferred_or_dead_lettered(
    sessions: async_sessionmaker[AsyncSession],
) -> None:
    feed_id, dead_id = await make_feed(sessions, unique("gone"))
    now = datetime.now(UTC)
    missing = uuid4()
    async with sessions.begin() as db:
        assert await abandon(db, feed_id, missing, now) is False
        assert await defer(db, feed_id, missing, now) is False
        assert await dead_letter(db, feed_id, missing, dead_id, now) is False


async def test_a_deferral_keeps_its_changes_as_properties_of_the_message(
    sessions: async_sessionmaker[AsyncSession],
) -> None:
    feed_id, _ = await make_feed(sessions, unique("defchg"))
    await send(sessions, feed_id, encoded("one"))
    receipt = await lock_one(sessions, feed_id)
    async with sessions.begin() as db:
        assert await defer(db, feed_id, receipt, datetime.now(UTC), {"Reason": "later"}) is True
    [row] = await rows_of(sessions, feed_id)
    assert row.attributes[PROPERTY + "Reason"] == "later"
    assert row.visible_at == DEFERRED_AT
    assert row.receipt is None


async def test_a_dead_letter_with_no_dead_letter_feed_removes_the_message(
    sessions: async_sessionmaker[AsyncSession],
) -> None:
    feed_id, _ = await make_feed(sessions, unique("nodlq"))
    await send(sessions, feed_id, encoded("one"))
    receipt = await lock_one(sessions, feed_id)
    async with sessions.begin() as db:
        assert await dead_letter(db, feed_id, receipt, None, datetime.now(UTC)) is True
    assert await rows_of(sessions, feed_id) == []


async def test_an_outcome_that_is_not_a_settlement_leaves_the_message_held(
    sessions: async_sessionmaker[AsyncSession],
) -> None:
    feed_id, _ = await make_feed(sessions, unique("held"))
    await send(sessions, feed_id, encoded("one"))
    receipt = await lock_one(sessions, feed_id)
    async with sessions.begin() as db:
        assert (
            await apply(db, feed_id, None, receipt, Outcome("received"), datetime.now(UTC)) is False
        )
    [row] = await rows_of(sessions, feed_id)
    assert row.receipt == receipt


async def test_a_time_to_live_in_the_header_is_how_long_the_message_is_kept(
    sessions: async_sessionmaker[AsyncSession],
) -> None:
    feed_id, _ = await make_feed(sessions, unique("ttl"))
    raw = encode_message(Message(header={"ttl": 5000}, value="body"))
    await Sender(sessions, feed_id=feed_id, owner=unique("o")).send(raw, True)
    [row] = await rows_of(sessions, feed_id)
    assert row.expires_at - row.sent_at == timedelta(seconds=5)


def test_an_entity_with_no_time_to_live_setting_leaves_the_sender_default() -> None:
    assert ttl_of({}) is None


def test_a_time_to_live_setting_of_none_keeps_messages_as_long_as_the_bus_can() -> None:
    assert ttl_of({"default_ttl_seconds": None}) == MAX_TTL


def test_a_time_to_live_setting_is_read_in_seconds_and_kept_at_least_one_second() -> None:
    assert ttl_of({"default_ttl_seconds": 30}) == timedelta(seconds=30)
    assert ttl_of({"default_ttl_seconds": 0}) == timedelta(seconds=1)


def test_a_scheduled_time_that_cannot_be_read_is_no_delay() -> None:
    assert _delay(10**30, datetime.now(UTC)) == timedelta(0)


async def test_a_wait_with_no_hidden_message_ends_when_its_wake_up_comes() -> None:
    woken = asyncio.Event()
    woken.set()
    await asyncio.wait_for(_wait(woken, None), timeout=5)


async def test_a_wait_for_a_hidden_message_that_is_already_due_ends_at_once() -> None:
    due = datetime.now(UTC) - timedelta(seconds=1)
    await asyncio.wait_for(_wait(asyncio.Event(), due), timeout=5)


async def test_a_token_that_has_ended_detaches_its_link_as_unauthorized() -> None:
    link = FakeLink()
    await _end_at(cast(Link, link), datetime.now(UTC) - timedelta(seconds=1))
    assert link.detached == [(UNAUTHORIZED, "The token for this link has ended.")]


async def test_an_expired_message_moves_to_the_dead_letter_feed_and_a_later_poll_moves_nothing(
    sessions: async_sessionmaker[AsyncSession],
) -> None:
    feed_id, dead_id = await make_feed(sessions, unique("expiring"))
    await send(sessions, feed_id, encoded("old"))
    async with sessions.begin() as db:
        await db.execute(
            update(CloudFeedMessage)
            .where(CloudFeedMessage.feed_id == feed_id)
            .values(expires_at=datetime.now(UTC) - timedelta(minutes=1))
        )
    keeper = Receiver(sessions, watch, feed_id, dead_id, Policy(dead_on_expiry=True))
    assert await keeper.poll(1) == []
    [dead] = await rows_of(sessions, dead_id)
    assert dead.attributes[PROPERTY + REASON] == "TTLExpiredException"
    assert await keeper.poll(1) == []
    assert len(await rows_of(sessions, dead_id)) == 1


async def test_a_send_to_a_queue_that_was_deleted_is_refused_as_not_found_and_stores_nothing(
    sessions: async_sessionmaker[AsyncSession],
) -> None:
    feed_id, _ = await make_feed(sessions, unique("deleted"))
    async with sessions.begin() as db:
        await db.execute(delete(CloudFeed).where(CloudFeed.id == feed_id))
    node = Sender(sessions, feed_id=feed_id, owner=unique("o"))
    outcome = await node.send(encoded("one"), True)
    assert outcome.state == "rejected"
    assert outcome.condition == NOT_FOUND
