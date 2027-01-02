"""The messages of the bus on the database: settlements, dead letters, deferred messages, scheduled
sends, batches, sessions, duplicates and time to live. Nothing here waits on the clock: a test
that needs a message to be late makes it late in its own data."""

import asyncio
import contextlib
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from app.cloud.bus import DEFER, Delivery, LinkRefused, Outcome
from app.cloud.bus.batch import split_batch
from app.cloud.bus.codec import Array, Message, decode_message, encode_message
from app.cloud.bus.management import (
    CANCEL,
    RECEIVE_BY_SEQUENCE,
    SCHEDULE,
    Management,
)
from app.cloud.bus.nodes import (
    CLOUD,
    DEFAULT_POLICY,
    DEFERRED_AT,
    PROPERTY,
    Policy,
    Receiver,
    Sender,
    duplicate_window,
    policy_of,
    prepare,
)
from app.cloud.bus.sessions import SESSION_UNAVAILABLE, SessionReceiver, get_state, set_state
from app.cloud.topics import feeds
from app.config import Settings
from app.models import CloudBusSession, CloudFeed, CloudFeedMessage

DEAD = "/$DeadLetterQueue"


@pytest.fixture
async def sessions(
    cloud_settings: Settings, tables: None
) -> AsyncIterator[async_sessionmaker[AsyncSession]]:
    engine = create_async_engine(cloud_settings.database_url)
    yield async_sessionmaker(engine, expire_on_commit=False)
    await engine.dispose()


def watch(key: object) -> contextlib.AbstractContextManager[asyncio.Event]:
    return contextlib.nullcontext(asyncio.Event())


def encoded(**parts: Any) -> bytes:
    """A message as a client sends it: the parts are the properties, the annotations and the
    body."""
    message = Message(
        properties=parts.get("properties", {}),
        annotations=parts.get("annotations", {}),
        header=parts.get("header", {}),
        value=parts.get("value", "body"),
    )
    return encode_message(message)


async def make_feed(
    sessions: async_sessionmaker[AsyncSession], name: str, **settings: Any
) -> tuple[int, int]:
    """A queue and its dead letter queue, and the queue's id and the dead letter's id."""
    async with sessions.begin() as session:
        feed = CloudFeed(cloud=CLOUD, scope="", name=name, settings=settings)
        dead = CloudFeed(cloud=CLOUD, scope="", name=name + DEAD)
        session.add_all([feed, dead])
        await session.flush()
        return feed.id, dead.id


async def send(sessions: async_sessionmaker[AsyncSession], feed_id: int, raw: bytes) -> Any:
    return await Sender(sessions, feed_id=feed_id).send(raw, settled=False)


async def take_one(
    sessions: async_sessionmaker[AsyncSession],
    feed_id: int,
    dead_id: int | None,
    policy: Policy = DEFAULT_POLICY,
) -> Delivery:
    receiver = Receiver(sessions, watch, feed_id, dead_id, policy)
    return (await receiver.poll(1))[0]


async def rows_of(
    sessions: async_sessionmaker[AsyncSession], feed_id: int
) -> list[CloudFeedMessage]:
    async with sessions.begin() as session:
        found = await session.execute(
            select(CloudFeedMessage)
            .where(CloudFeedMessage.feed_id == feed_id)
            .order_by(CloudFeedMessage.id)
        )
        return list(found.scalars())


async def call(
    sessions: async_sessionmaker[AsyncSession],
    feed_id: int,
    dead_id: int | None,
    operation: str,
    body: dict[str, Any],
    policy: Policy = DEFAULT_POLICY,
) -> Message:
    request = Message(application={"operation": operation}, value=body)
    return await Management(sessions, feed_id, dead_id, policy).request(request)


def test_policy_reads_the_lock_and_the_attempts_from_the_settings() -> None:
    assert policy_of({}) == Policy()
    chosen = policy_of({"lock_seconds": 30, "max_delivery_count": 3})
    assert chosen.lease == timedelta(seconds=30)
    assert chosen.max_attempts == 3
    # A lock is capped at five minutes, and a bad value is the default.
    assert policy_of({"lock_seconds": 9999}).lease == timedelta(minutes=5)
    assert policy_of({"lock_seconds": True, "max_delivery_count": "x"}) == Policy()


def test_duplicate_window_only_when_the_entity_asks() -> None:
    assert duplicate_window({}) is None
    assert duplicate_window({"requires_duplicate_detection": True}) == timedelta(minutes=10)
    assert duplicate_window(
        {"requires_duplicate_detection": True, "duplicate_window_seconds": 1}
    ) == timedelta(seconds=1)


def test_prepare_reads_the_group_and_the_message_id() -> None:
    raw = encoded(properties={"message-id": "m1", "group-id": "s1"})
    item = prepare(raw, datetime.now(UTC))
    assert (item.dedup, item.session) == ("m1", "s1")


async def test_a_receive_and_delete_link_takes_the_message_for_good(
    sessions: async_sessionmaker[AsyncSession],
) -> None:
    feed_id, dead_id = await make_feed(sessions, "bus-msg-delete")
    await send(sessions, feed_id, encoded(properties={"message-id": "a"}))
    delivery = await take_one(sessions, feed_id, dead_id, Policy(settled=True))
    assert delivery.payload
    assert await rows_of(sessions, feed_id) == []


async def test_a_take_keeps_the_body_bytes_as_sent(
    sessions: async_sessionmaker[AsyncSession],
) -> None:
    feed_id, dead_id = await make_feed(sessions, "bus-msg-bytes")
    raw = encoded(properties={"message-id": "b", "subject": "s"}, value="same")
    await send(sessions, feed_id, raw)
    delivery = await take_one(sessions, feed_id, dead_id)
    back = decode_message(delivery.payload)
    assert back.value == "same"
    assert back.properties["subject"] == "s"
    assert back.annotations["x-opt-sequence-number"] > 0


async def test_accepted_completes_the_message(sessions: async_sessionmaker[AsyncSession]) -> None:
    feed_id, dead_id = await make_feed(sessions, "bus-msg-complete")
    await send(sessions, feed_id, encoded())
    receiver = Receiver(sessions, watch, feed_id, dead_id)
    delivery = (await receiver.take(1))[0]
    await receiver.settle(delivery, Outcome("accepted"))
    assert await rows_of(sessions, feed_id) == []


async def test_abandon_makes_the_message_ready_again_with_its_property_changes(
    sessions: async_sessionmaker[AsyncSession],
) -> None:
    feed_id, dead_id = await make_feed(sessions, "bus-msg-abandon")
    await send(sessions, feed_id, encoded())
    receiver = Receiver(sessions, watch, feed_id, dead_id)
    delivery = (await receiver.take(1))[0]
    changed = Outcome("modified", failed=True, changes={"stage": "two"})
    await receiver.settle(delivery, changed)
    again = (await receiver.poll(1))[0]
    assert decode_message(again.payload).application["stage"] == "two"


async def test_defer_hides_the_message_until_it_is_received_by_sequence(
    sessions: async_sessionmaker[AsyncSession],
) -> None:
    feed_id, dead_id = await make_feed(sessions, "bus-msg-defer")
    await send(sessions, feed_id, encoded())
    receiver = Receiver(sessions, watch, feed_id, dead_id)
    delivery = (await receiver.take(1))[0]
    await receiver.settle(delivery, DEFER)
    assert await receiver.poll(1) == []
    (row,) = await rows_of(sessions, feed_id)
    assert row.visible_at == DEFERRED_AT
    reply = await call(
        sessions,
        feed_id,
        dead_id,
        RECEIVE_BY_SEQUENCE,
        {"sequence-numbers": Array([row.id], 0x81), "receiver-settle-mode": 0},
    )
    assert reply.application["statusCode"] == 200
    (found,) = reply.value["messages"]
    assert found["lock-token"]
    assert await receiver.poll(1) == []


async def test_a_rejected_delivery_goes_to_the_dead_letter_feed_with_its_reason(
    sessions: async_sessionmaker[AsyncSession],
) -> None:
    feed_id, dead_id = await make_feed(sessions, "bus-msg-dead")
    await send(sessions, feed_id, encoded())
    receiver = Receiver(sessions, watch, feed_id, dead_id)
    delivery = (await receiver.take(1))[0]
    rejected = Outcome(
        "rejected",
        "com.microsoft:dead-letter",
        info={"DeadLetterReason": "too-big", "DeadLetterErrorDescription": "It was big."},
    )
    await receiver.settle(delivery, rejected)
    assert await receiver.poll(1) == []
    (dead_row,) = await rows_of(sessions, dead_id)
    assert dead_row.attributes[PROPERTY + "DeadLetterReason"] == "too-big"
    dead = await take_one(sessions, dead_id, None)
    assert decode_message(dead.payload).application["DeadLetterErrorDescription"] == "It was big."


async def test_a_message_past_its_time_to_live_is_dead_lettered_when_a_receiver_looks(
    sessions: async_sessionmaker[AsyncSession],
) -> None:
    feed_id, dead_id = await make_feed(sessions, "bus-msg-ttl")
    now = datetime.now(UTC)
    async with sessions.begin() as session:
        await feeds.put(
            session,
            feed_id,
            encoded(),
            now=now - timedelta(seconds=2),
            retention=timedelta(seconds=1),
        )
    # An entity keeps its expired messages in the dead letter queue only when it asks for that.
    keeps = Policy(dead_on_expiry=True)
    await Receiver(sessions, watch, feed_id, dead_id, keeps).poll(1)
    (dead_row,) = await rows_of(sessions, dead_id)
    assert dead_row.attributes[PROPERTY + "DeadLetterReason"] == "TTLExpiredException"


async def test_a_scheduled_message_can_be_cancelled_before_it_is_due(
    sessions: async_sessionmaker[AsyncSession],
) -> None:
    feed_id, dead_id = await make_feed(sessions, "bus-msg-schedule")
    due = int((datetime.now(UTC) + timedelta(hours=1)).timestamp() * 1000)
    raw = encoded(annotations={"x-opt-scheduled-enqueue-time": due})
    reply = await call(sessions, feed_id, dead_id, SCHEDULE, {"messages": [{"message": raw}]})
    assert reply.application["statusCode"] == 200
    (number,) = list(reply.value["sequence-numbers"].items)
    await call(sessions, feed_id, dead_id, CANCEL, {"sequence-numbers": Array([number], 0x81)})
    assert await rows_of(sessions, feed_id) == []


async def test_a_batch_is_split_into_its_messages_and_kept_whole(
    sessions: async_sessionmaker[AsyncSession],
) -> None:
    feed_id, _ = await make_feed(sessions, "bus-msg-batch")
    first, second = encoded(value="one"), encoded(value="two")
    batch = encode_message(Message(data=[first, second]))
    assert split_batch(batch) == [first, second]
    await Sender(sessions, feed_id=feed_id).send_batch(split_batch(batch), settled=False)
    assert [row.body for row in await rows_of(sessions, feed_id)] == [first, second]


async def test_a_duplicate_id_inside_the_window_is_dropped(
    sessions: async_sessionmaker[AsyncSession],
) -> None:
    feed_id, _ = await make_feed(sessions, "bus-msg-dup", requires_duplicate_detection=True)
    window = duplicate_window({"requires_duplicate_detection": True})
    sender = Sender(sessions, feed_id=feed_id, owner="bus-msg-dup", window=window)
    raw = encoded(properties={"message-id": "same"})
    await sender.send(raw, settled=False)
    await sender.send(raw, settled=False)
    assert len(await rows_of(sessions, feed_id)) == 1


async def test_a_session_is_read_in_order_by_one_reader_at_a_time(
    sessions: async_sessionmaker[AsyncSession],
) -> None:
    feed_id, dead_id = await make_feed(sessions, "bus-msg-session")
    for text in ("first", "second"):
        await send(sessions, feed_id, encoded(properties={"group-id": "s1"}, value=text))
    reader = SessionReceiver(sessions, watch, feed_id, dead_id, wanted=None)
    await reader.open()
    assert reader.accepted_session is not None
    held = await reader.poll(5)
    assert [decode_message(d.payload).value for d in held] == ["first", "second"]
    other = SessionReceiver(sessions, watch, feed_id, dead_id, wanted="s1")
    with pytest.raises(LinkRefused) as refused:
        await other.open()
    assert refused.value.condition == SESSION_UNAVAILABLE
    await reader.settle(held[0], Outcome("accepted"))
    assert await reader.poll(5) == []
    await reader.close()
    assert await self_lock_is_free(sessions, feed_id, "s1")


async def self_lock_is_free(
    sessions: async_sessionmaker[AsyncSession], feed_id: int, session_id: str
) -> bool:
    async with sessions.begin() as session:
        row = await session.get(CloudBusSession, (feed_id, session_id))
        return row is not None and row.locked_until is None


async def test_the_session_state_is_kept_as_bytes(
    sessions: async_sessionmaker[AsyncSession],
) -> None:
    feed_id, dead_id = await make_feed(sessions, "bus-msg-state")
    await call(
        sessions,
        feed_id,
        dead_id,
        "com.microsoft:set-session-state",
        {"session-id": "s9", "session-state": b"\x01"},
    )
    reply = await call(
        sessions, feed_id, dead_id, "com.microsoft:get-session-state", {"session-id": "s9"}
    )
    assert reply.value == {"session-state": b"\x01"}
    async with sessions.begin() as session:
        assert await get_state(session, feed_id, "s9") == b"\x01"
        await set_state(session, feed_id, "s9", None)


async def test_a_lock_that_ran_out_cannot_be_renewed(
    sessions: async_sessionmaker[AsyncSession],
) -> None:
    feed_id, dead_id = await make_feed(sessions, "bus-msg-renew")
    reply = await call(
        sessions, feed_id, dead_id, "com.microsoft:renew-session-lock", {"session-id": "nobody"}
    )
    assert reply.application["statusCode"] == 410
