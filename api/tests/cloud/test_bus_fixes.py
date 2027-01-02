"""The fixes of the second round: the error keys of replies, the session list, a next free session
that waits, the dead letter of a session message past its deliveries, scheduled copies on a topic,
the idle clock and its sweep, the expiry flag, and the key's prefix on forwards. Nothing here waits
on the clock: a test that needs a time makes it in its own data."""

import asyncio
import contextlib
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from functools import partial
from typing import Any
from uuid import uuid4

import pytest
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from app.cloud.bus import LinkRefused, forwarding
from app.cloud.bus import sessions as sessions_module
from app.cloud.bus.admin import delete_idle
from app.cloud.bus.codec import Message, Timestamp
from app.cloud.bus.management import CANCEL, LIST_SESSIONS, PEEK, SCHEDULE, Management
from app.cloud.bus.nodes import (
    CLOUD,
    PROPERTY,
    REASON,
    SCHEDULED,
    Policy,
    Receiver,
    Sender,
    policy_of,
)
from app.cloud.bus.replies import reply_to
from app.cloud.bus.sessions import SESSION_UNAVAILABLE, SessionReceiver, accept, set_state
from app.cloud.topics import feeds
from app.config import Settings
from app.models import CloudFeed, CloudFeedMessage, CloudTopic

from .test_bus_messages import encoded, make_feed, send


@pytest.fixture
async def sessions(
    cloud_settings: Settings, tables: None
) -> AsyncIterator[async_sessionmaker[AsyncSession]]:
    engine = create_async_engine(cloud_settings.database_url)
    yield async_sessionmaker(engine, expire_on_commit=False)
    await engine.dispose()


def watch(key: object) -> contextlib.AbstractContextManager[asyncio.Event]:
    return contextlib.nullcontext(asyncio.Event())


def in_ms(moment: datetime) -> int:
    return int(moment.timestamp() * 1000)


async def ids_in(sessions: async_sessionmaker[AsyncSession], feed_id: int) -> list[int]:
    async with sessions.begin() as db:
        found = await db.scalars(
            select(CloudFeedMessage.id).where(CloudFeedMessage.feed_id == feed_id)
        )
        return list(found.all())


async def listing(node: Management, body: dict[str, Any]) -> Message:
    return await node.request(Message(application={"operation": LIST_SESSIONS}, value=body))


# Replies


def test_an_error_reply_carries_its_condition_in_the_error_condition_property() -> None:
    request = Message(properties={"message-id": "m-1"})
    reply = reply_to(request, 404, "gone", error="com.microsoft:message-not-found")
    assert reply.application["error-condition"] == "com.microsoft:message-not-found"
    assert reply.properties["correlation-id"] == "m-1"


# The session list


async def test_the_session_list_gives_the_sessions_with_messages_or_state_in_order(
    sessions: async_sessionmaker[AsyncSession],
) -> None:
    feed_id, _ = await make_feed(sessions, "bus-list")
    await send(sessions, feed_id, encoded(properties={"group-id": "b"}))
    await send(sessions, feed_id, encoded(properties={"group-id": "a"}))
    async with sessions.begin() as db:
        await set_state(db, feed_id, "c", b"state")
    node = Management(sessions, feed_id)
    everything = await listing(node, {"skip": 0, "top": 100})
    assert everything.value == {"sessions-ids": [b"a", b"b", b"c"]}
    page = await listing(node, {"skip": 0, "top": 2})
    assert page.value == {"sessions-ids": [b"a", b"b"]}
    rest = await listing(node, {"skip": 2, "top": 100})
    assert rest.value == {"sessions-ids": [b"c"]}
    sentinel = {"last-updated-time": 253402300800000, "skip": 0, "top": 100}
    with_sentinel = await listing(node, sentinel)
    assert with_sentinel.value == {"sessions-ids": [b"a", b"b", b"c"]}


async def test_the_session_list_filters_on_when_a_state_was_set(
    sessions: async_sessionmaker[AsyncSession],
) -> None:
    feed_id, _ = await make_feed(sessions, "bus-list-since")
    async with sessions.begin() as db:
        await set_state(db, feed_id, "old", b"x")
    node = Management(sessions, feed_id)
    early = await listing(node, {"last-updated-time": 1000, "skip": 0, "top": 100})
    assert early.value == {"sessions-ids": [b"old"]}
    future = in_ms(datetime.now(UTC) + timedelta(hours=1))
    late = await listing(node, {"last-updated-time": future, "skip": 0, "top": 100})
    assert late.value == {"sessions-ids": []}


async def test_a_session_list_with_a_bad_skip_or_time_is_refused(
    sessions: async_sessionmaker[AsyncSession],
) -> None:
    feed_id, _ = await make_feed(sessions, "bus-list-bad")
    node = Management(sessions, feed_id)
    for body in (
        {"skip": -1, "top": 5},
        {"skip": 0, "top": 0},
        {"last-updated-time": -5, "skip": 0, "top": 5},
        {"last-updated-time": "soon", "skip": 0, "top": 5},
    ):
        reply = await listing(node, body)
        assert reply.application["statusCode"] == 400, body


# Next free sessions


async def test_a_next_free_session_waits_until_one_is_released(
    sessions: async_sessionmaker[AsyncSession],
) -> None:
    feed_id, _ = await make_feed(sessions, "bus-wait")
    await send(sessions, feed_id, encoded(properties={"group-id": "s1"}))
    holder = SessionReceiver(sessions, watch, feed_id, None, "s1")
    await holder.open()
    event = asyncio.Event()
    waiter = SessionReceiver(
        sessions, lambda key: contextlib.nullcontext(event), feed_id, None, None
    )
    task = asyncio.create_task(waiter.open())
    await asyncio.sleep(0.05)
    assert not task.done()
    await holder.close()
    event.set()
    await asyncio.wait_for(task, timeout=5)
    assert waiter.accepted_session is not None
    assert waiter.accepted_session[0] == "s1"


async def test_a_session_asked_by_id_that_is_held_is_refused_at_once(
    sessions: async_sessionmaker[AsyncSession],
) -> None:
    feed_id, _ = await make_feed(sessions, "bus-held")
    await send(sessions, feed_id, encoded(properties={"group-id": "s1"}))
    holder = SessionReceiver(sessions, watch, feed_id, None, "s1")
    await holder.open()
    asker = SessionReceiver(sessions, watch, feed_id, None, "s1")
    with pytest.raises(LinkRefused) as refused:
        await asker.open()
    assert refused.value.condition == SESSION_UNAVAILABLE


async def test_a_next_free_session_is_refused_when_none_comes_before_the_deadline(
    sessions: async_sessionmaker[AsyncSession], monkeypatch: pytest.MonkeyPatch
) -> None:
    feed_id, _ = await make_feed(sessions, "bus-none")
    monkeypatch.setattr(sessions_module, "ACCEPT_WAIT", timedelta(0))
    node = SessionReceiver(sessions, watch, feed_id, None, None)
    with pytest.raises(LinkRefused) as refused:
        await node.open()
    assert refused.value.condition == SESSION_UNAVAILABLE


async def test_a_new_session_is_made_once_and_locked_once(
    sessions: async_sessionmaker[AsyncSession],
) -> None:
    feed_id, _ = await make_feed(sessions, "bus-new")
    now = datetime.now(UTC)
    async with sessions.begin() as db:
        first = await accept(db, feed_id, "new", now, timedelta(minutes=1), uuid4())
    async with sessions.begin() as db:
        second = await accept(db, feed_id, "new", now, timedelta(minutes=1), uuid4())
    assert first == "new"
    assert second is None


async def test_a_session_message_past_its_deliveries_is_dead_lettered_with_the_reason(
    sessions: async_sessionmaker[AsyncSession],
) -> None:
    feed_id, dead_id = await make_feed(sessions, "bus-session-max")
    await send(sessions, feed_id, encoded(properties={"group-id": "s1"}))
    async with sessions.begin() as db:
        await db.execute(
            update(CloudFeedMessage).where(CloudFeedMessage.feed_id == feed_id).values(attempts=1)
        )
    node = SessionReceiver(sessions, watch, feed_id, dead_id, None, Policy(max_attempts=1))
    await node.open()
    assert await node.poll(1) == []
    async with sessions.begin() as db:
        found = await db.scalars(
            select(CloudFeedMessage).where(CloudFeedMessage.feed_id == dead_id)
        )
        [moved] = list(found.all())
    assert moved.attributes[PROPERTY + REASON] == "MaxDeliveryCountExceeded"


# Scheduled messages on a topic


async def topic_with_subscriptions(
    sessions: async_sessionmaker[AsyncSession], name: str, subscriptions: list[str]
) -> tuple[int, list[int]]:
    async with sessions.begin() as db:
        topic = CloudTopic(cloud=CLOUD, scope="", name=name, settings={})
        db.add(topic)
        await db.flush()
        rows = [
            CloudFeed(
                cloud=CLOUD,
                scope="",
                name=f"{name}/Subscriptions/{sub}",
                topic_id=topic.id,
                settings={},
            )
            for sub in subscriptions
        ]
        db.add_all(rows)
        await db.flush()
        return topic.id, [row.id for row in rows]


async def test_a_scheduled_topic_message_is_copied_to_each_subscription_and_cancelled_in_all(
    sessions: async_sessionmaker[AsyncSession],
) -> None:
    topic_id, subs = await topic_with_subscriptions(sessions, "bus-topic", ["a", "b"])
    node = Management(sessions, None, topic_id=topic_id)
    later = Timestamp(in_ms(datetime.now(UTC) + timedelta(hours=1)))
    raw = encoded(annotations={SCHEDULED: later})
    scheduled = await node.request(
        Message(application={"operation": SCHEDULE}, value={"messages": [{"message": raw}]})
    )
    assert scheduled.application["statusCode"] == 200
    [number] = scheduled.value["sequence-numbers"].items
    async with sessions.begin() as db:
        found = await db.scalars(select(CloudFeedMessage).where(CloudFeedMessage.feed_id.in_(subs)))
        copies = list(found.all())
    assert len(copies) == 2
    assert all(copy.settings["topic_sequence"] == number for copy in copies)
    cancelled = await node.request(
        Message(application={"operation": CANCEL}, value={"sequence-numbers": [number]})
    )
    assert cancelled.application["statusCode"] == 200
    async with sessions.begin() as db:
        found = await db.scalars(select(CloudFeedMessage).where(CloudFeedMessage.feed_id.in_(subs)))
        assert list(found.all()) == []


async def test_a_topic_management_link_takes_only_the_scheduled_calls(
    sessions: async_sessionmaker[AsyncSession],
) -> None:
    topic_id, _ = await topic_with_subscriptions(sessions, "bus-topic-peek", ["a"])
    node = Management(sessions, None, topic_id=topic_id)
    reply = await node.request(
        Message(application={"operation": PEEK}, value={"from-sequence-number": 0})
    )
    assert reply.application["statusCode"] == 403


# The idle clock and its sweep


async def updated_at(sessions: async_sessionmaker[AsyncSession], feed_id: int) -> datetime:
    async with sessions.begin() as db:
        feed = await db.get(CloudFeed, feed_id)
        assert feed is not None
        return feed.updated_at


async def test_an_entity_idle_past_its_time_is_deleted_with_its_dead_letters(
    sessions: async_sessionmaker[AsyncSession],
) -> None:
    idle_id, _ = await make_feed(sessions, "bus-idle", auto_delete_idle_seconds=60)
    await make_feed(sessions, "bus-busy", auto_delete_idle_seconds=60)
    now = datetime.now(UTC)
    async with sessions.begin() as db:
        await db.execute(
            update(CloudFeed)
            .where(CloudFeed.id == idle_id)
            .values(updated_at=now - timedelta(minutes=5))
        )
    assert await delete_idle(sessions, now) == ["bus-idle"]
    async with sessions.begin() as db:
        names = set((await db.scalars(select(CloudFeed.name))).all())
    assert "bus-idle" not in names
    assert "bus-idle/$DeadLetterQueue" not in names
    assert {"bus-busy", "bus-busy/$DeadLetterQueue"} <= names


async def test_an_entity_with_no_idle_setting_is_never_deleted(
    sessions: async_sessionmaker[AsyncSession],
) -> None:
    feed_id, _ = await make_feed(sessions, "bus-forever")
    async with sessions.begin() as db:
        await db.execute(
            update(CloudFeed)
            .where(CloudFeed.id == feed_id)
            .values(updated_at=datetime(2000, 1, 1, tzinfo=UTC))
        )
    assert await delete_idle(sessions, datetime.now(UTC)) == []


async def test_an_idle_subscription_is_swept_as_a_subscription_and_the_topic_stays(
    sessions: async_sessionmaker[AsyncSession],
) -> None:
    async with sessions.begin() as db:
        topic = CloudTopic(cloud=CLOUD, scope="", name="bus-sweep-topic", settings={})
        db.add(topic)
        await db.flush()
        sub = CloudFeed(
            cloud=CLOUD,
            scope="",
            name="bus-sweep-sub",
            topic_id=topic.id,
            settings={"auto_delete_idle_seconds": 60},
        )
        db.add(sub)
        await db.flush()
        sub_id, topic_id = sub.id, topic.id
    now = datetime.now(UTC)
    async with sessions.begin() as db:
        await db.execute(
            update(CloudFeed)
            .where(CloudFeed.id == sub_id)
            .values(updated_at=now - timedelta(minutes=5))
        )
    assert await delete_idle(sessions, now) == ["bus-sweep-sub"]
    async with sessions.begin() as db:
        assert await db.get(CloudFeed, sub_id) is None
        assert await db.get(CloudTopic, topic_id) is not None


async def test_a_send_moves_the_idle_clock_on_at_most_once_a_minute(
    sessions: async_sessionmaker[AsyncSession],
) -> None:
    feed_id, _ = await make_feed(sessions, "bus-touch", auto_delete_idle_seconds=600)
    now = datetime.now(UTC)
    async with sessions.begin() as db:
        await db.execute(
            update(CloudFeed)
            .where(CloudFeed.id == feed_id)
            .values(updated_at=now - timedelta(seconds=30))
        )
    await send(sessions, feed_id, encoded())
    assert await updated_at(sessions, feed_id) < now - timedelta(seconds=29)
    async with sessions.begin() as db:
        await db.execute(
            update(CloudFeed)
            .where(CloudFeed.id == feed_id)
            .values(updated_at=now - timedelta(minutes=5))
        )
    await send(sessions, feed_id, encoded())
    assert await updated_at(sessions, feed_id) >= now - timedelta(seconds=1)


# The expiry flag


def test_the_expiry_flag_is_read_from_the_entity() -> None:
    assert policy_of({}).dead_on_expiry is False
    assert policy_of({"dead_letter_on_expiry": True}).dead_on_expiry is True
    assert policy_of({"dead_letter_on_expiry": "yes"}).dead_on_expiry is False


async def test_an_expired_message_is_dropped_unless_the_entity_keeps_its_dead_letters(
    sessions: async_sessionmaker[AsyncSession],
) -> None:
    feed_id, dead_id = await make_feed(sessions, "bus-expiry")
    async with sessions.begin() as db:
        await feeds.put(
            db,
            feed_id,
            encoded(),
            now=datetime.now(UTC) - timedelta(seconds=2),
            retention=timedelta(seconds=1),
        )
    assert await Receiver(sessions, watch, feed_id, dead_id, Policy()).poll(1) == []
    assert await ids_in(sessions, feed_id) == []
    assert await ids_in(sessions, dead_id) == []


async def test_an_expired_message_goes_to_the_dead_letter_queue_when_the_entity_keeps_them(
    sessions: async_sessionmaker[AsyncSession],
) -> None:
    feed_id, dead_id = await make_feed(sessions, "bus-expiry-kept")
    async with sessions.begin() as db:
        await feeds.put(
            db,
            feed_id,
            encoded(),
            now=datetime.now(UTC) - timedelta(seconds=2),
            retention=timedelta(seconds=1),
        )
    keeps = Policy(dead_on_expiry=True)
    assert await Receiver(sessions, watch, feed_id, dead_id, keeps).poll(1) == []
    assert await ids_in(sessions, feed_id) == []
    assert len(await ids_in(sessions, dead_id)) == 1


# The key's prefix on forwards


async def test_a_forward_to_a_name_outside_the_keys_prefix_keeps_the_message(
    sessions: async_sessionmaker[AsyncSession],
) -> None:
    feed_id, _ = await make_feed(sessions, "orders-a", forward_to="billing-b")
    target_id, _ = await make_feed(sessions, "billing-b")
    keep_here = Sender(sessions, feed_id=feed_id, allowed=partial(feeds.allowed, "orders-"))
    await keep_here.send(encoded(), settled=False)
    assert len(await ids_in(sessions, feed_id)) == 1
    assert await ids_in(sessions, target_id) == []
    await Sender(sessions, feed_id=feed_id).send(encoded(), settled=False)
    assert len(await ids_in(sessions, target_id)) == 1


async def test_a_dead_letter_forward_the_key_may_not_name_keeps_the_dead_letter_queue(
    sessions: async_sessionmaker[AsyncSession],
) -> None:
    feed_id, dead_id = await make_feed(sessions, "orders-c", forward_dead_lettered_to="billing-d")
    await make_feed(sessions, "billing-d")
    async with sessions.begin() as db:
        feed = await db.get(CloudFeed, feed_id)
        assert feed is not None
        kept = await forwarding.dead_letter_target(
            db, feed, dead_id, partial(feeds.allowed, "orders-")
        )
        moved = await forwarding.dead_letter_target(db, feed, dead_id)
    assert kept == dead_id
    assert moved != dead_id
