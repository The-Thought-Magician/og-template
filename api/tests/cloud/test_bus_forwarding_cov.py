"""Forwarding that the other bus tests do not reach: a forward to a topic fans out to its
subscriptions, a forward to a name that is gone keeps the message, and a dead letter follows a
chain of forwards to its end, stopping at a missing or forbidden name or after four hops."""

from __future__ import annotations

from collections.abc import AsyncIterator
from functools import partial

import pytest
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from app.cloud.bus import forwarding
from app.cloud.bus.broker import SCOPE
from app.cloud.bus.nodes import CLOUD, Sender
from app.cloud.topics import feeds
from app.config import Settings
from app.models import CloudFeed, CloudTopic

from .test_bus_admin import count_rows, make_feed, plain, unique


@pytest.fixture
async def sessions(
    cloud_settings: Settings, tables: None
) -> AsyncIterator[async_sessionmaker[AsyncSession]]:
    engine = create_async_engine(cloud_settings.database_url)
    yield async_sessionmaker(engine, expire_on_commit=False)
    await engine.dispose()


async def make_topic(
    sessions: async_sessionmaker[AsyncSession], name: str, subscriptions: list[str]
) -> list[int]:
    """A topic with one active subscription per name; the subscriptions' feed ids."""
    async with sessions.begin() as db:
        topic = CloudTopic(cloud=CLOUD, scope=SCOPE, name=name, settings={})
        db.add(topic)
        await db.flush()
        rows = [
            CloudFeed(
                cloud=CLOUD,
                scope=SCOPE,
                name=f"{name}/Subscriptions/{sub}",
                topic_id=topic.id,
                settings={},
            )
            for sub in subscriptions
        ]
        db.add_all(rows)
        await db.flush()
        return [row.id for row in rows]


async def id_of(sessions: async_sessionmaker[AsyncSession], name: str) -> int:
    async with sessions.begin() as db:
        found = await feeds.feed(db, CLOUD, SCOPE, name)
        assert found is not None
        return found.id


async def dead_letter_of(
    sessions: async_sessionmaker[AsyncSession],
    feed_id: int,
    dead_id: int,
    allowed: forwarding.Allowed = lambda name: True,
) -> int | None:
    async with sessions.begin() as db:
        feed = await db.get(CloudFeed, feed_id)
        assert feed is not None
        return await forwarding.dead_letter_target(db, feed, dead_id, allowed)


async def test_a_queue_forwarding_to_a_topic_sends_a_copy_to_each_subscription(
    sessions: async_sessionmaker[AsyncSession],
) -> None:
    topic_name, source_name = unique("ft"), unique("fsrc")
    subscriptions = await make_topic(sessions, topic_name, ["one", "two"])
    source = await make_feed(sessions, source_name, forward_to=topic_name)
    await Sender(sessions, feed_id=source, owner=source_name).send(plain(), True)
    assert await count_rows(sessions, source) == 0
    assert [await count_rows(sessions, sub) for sub in subscriptions] == [1, 1]


async def test_a_forward_to_a_name_that_is_not_there_keeps_the_message_where_it_is(
    sessions: async_sessionmaker[AsyncSession],
) -> None:
    source_name = unique("gone")
    source = await make_feed(sessions, source_name, forward_to=unique("nowhere"))
    await Sender(sessions, feed_id=source, owner=source_name).send(plain(), True)
    assert await count_rows(sessions, source) == 1


async def test_a_dead_letter_forward_to_a_name_that_is_not_there_keeps_the_dead_letter_queue(
    sessions: async_sessionmaker[AsyncSession],
) -> None:
    feed = await make_feed(sessions, unique("dlg"), forward_dead_lettered_to=unique("nowhere"))
    assert await dead_letter_of(sessions, feed, 999) == 999


async def test_a_dead_letter_follows_a_chain_of_forwards_to_its_last_feed(
    sessions: async_sessionmaker[AsyncSession],
) -> None:
    last_name, middle_name, first_name = unique("end"), unique("mid"), unique("first")
    await make_feed(sessions, last_name)
    await make_feed(sessions, middle_name, forward_to=last_name)
    await make_feed(sessions, first_name, forward_to=middle_name)
    source = await make_feed(sessions, unique("dlsrc"), forward_dead_lettered_to=first_name)
    assert await dead_letter_of(sessions, source, 999) == await id_of(sessions, last_name)


async def test_a_dead_letter_chain_stops_after_four_hops(
    sessions: async_sessionmaker[AsyncSession],
) -> None:
    names = [unique("hop") for _ in range(6)]
    for current, following in zip(names[:-1], names[1:], strict=True):
        await make_feed(sessions, current, forward_to=following)
    await make_feed(sessions, names[-1])
    source = await make_feed(sessions, unique("dlhop"), forward_dead_lettered_to=names[0])
    # The source names names[0]; four forwards from there reach names[4], not names[5].
    assert await dead_letter_of(sessions, source, 999) == await id_of(sessions, names[4])


async def test_a_dead_letter_chain_stops_at_a_forward_to_a_name_that_is_not_there(
    sessions: async_sessionmaker[AsyncSession],
) -> None:
    first_name = unique("dangling")
    first = await make_feed(sessions, first_name, forward_to=unique("absent"))
    source = await make_feed(sessions, unique("dlbad"), forward_dead_lettered_to=first_name)
    assert await dead_letter_of(sessions, source, 999) == first


async def test_a_dead_letter_chain_stops_before_a_name_the_key_may_not_reach(
    sessions: async_sessionmaker[AsyncSession],
) -> None:
    allowed = partial(feeds.allowed, "orders-")
    inside = await make_feed(sessions, "orders-in", forward_to="billing-out")
    await make_feed(sessions, "billing-out")
    source = await make_feed(sessions, "orders-src", forward_dead_lettered_to="orders-in")
    assert await dead_letter_of(sessions, source, 999, allowed) == inside
