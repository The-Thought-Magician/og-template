"""The session locks that the other session tests do not reach: a held session is renewed by its id
on the management link, a release with another lock token leaves the lock held, a link with no
session has no accepted session and reads nothing, and a session whose lock ran out is refused on
its next read."""

from __future__ import annotations

from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from app.cloud.bus import LinkRefused
from app.cloud.bus.codec import Message
from app.cloud.bus.management import RENEW_SESSION, Management
from app.cloud.bus.nodes import DEFAULT_POLICY
from app.cloud.bus.sessions import SESSION_LOST, SESSION_UNAVAILABLE, SessionReceiver, release
from app.config import Settings
from app.models import CloudBusSession

from .test_bus_fixes import watch
from .test_bus_messages import encoded, make_feed, send


@pytest.fixture
async def sessions(
    cloud_settings: Settings, tables: None
) -> AsyncIterator[async_sessionmaker[AsyncSession]]:
    engine = create_async_engine(cloud_settings.database_url)
    yield async_sessionmaker(engine, expire_on_commit=False)
    await engine.dispose()


def unique(prefix: str) -> str:
    return f"{prefix}{uuid4().hex[:10]}"


async def lock_of(sessions: async_sessionmaker[AsyncSession], feed_id: int) -> datetime | None:
    async with sessions.begin() as db:
        row = await db.scalar(
            select(CloudBusSession).where(
                CloudBusSession.feed_id == feed_id, CloudBusSession.session_id == "s1"
            )
        )
        assert row is not None
        return row.locked_until


async def test_a_held_session_is_renewed_by_its_id_and_its_lock_runs_later(
    sessions: async_sessionmaker[AsyncSession],
) -> None:
    feed_id, _ = await make_feed(sessions, unique("renew"))
    await send(sessions, feed_id, encoded(properties={"group-id": "s1"}))
    holder = SessionReceiver(sessions, watch, feed_id, None, "s1")
    await holder.open()
    before = await lock_of(sessions, feed_id)
    reply = await Management(sessions, feed_id, None, DEFAULT_POLICY).request(
        Message(application={"operation": RENEW_SESSION}, value={"session-id": "s1"})
    )
    assert int(reply.application["statusCode"]) == 200
    after = await lock_of(sessions, feed_id)
    assert before is not None and after is not None
    assert after > before
    await holder.close()


async def test_a_release_with_another_lock_token_leaves_the_session_held(
    sessions: async_sessionmaker[AsyncSession],
) -> None:
    feed_id, _ = await make_feed(sessions, unique("held"))
    await send(sessions, feed_id, encoded(properties={"group-id": "s1"}))
    holder = SessionReceiver(sessions, watch, feed_id, None, "s1")
    await holder.open()
    async with sessions.begin() as db:
        await release(db, feed_id, "s1", uuid4())
    asker = SessionReceiver(sessions, watch, feed_id, None, "s1")
    with pytest.raises(LinkRefused) as refused:
        await asker.open()
    assert refused.value.condition == SESSION_UNAVAILABLE
    await holder.close()


async def test_a_link_that_has_not_locked_a_session_has_no_accepted_session(
    sessions: async_sessionmaker[AsyncSession],
) -> None:
    feed_id, _ = await make_feed(sessions, unique("unlocked"))
    receiver = SessionReceiver(sessions, watch, feed_id, None, "s1")
    assert receiver.accepted_session is None


async def test_a_link_that_holds_no_session_reads_nothing_and_is_refused(
    sessions: async_sessionmaker[AsyncSession],
) -> None:
    feed_id, _ = await make_feed(sessions, unique("nohold"))
    await send(sessions, feed_id, encoded(properties={"group-id": "s1"}))
    receiver = SessionReceiver(sessions, watch, feed_id, None, "s1")
    with pytest.raises(LinkRefused) as refused:
        await receiver.poll(1)
    assert refused.value.condition == SESSION_LOST


async def test_a_session_whose_lock_ran_out_is_refused_on_its_next_read(
    sessions: async_sessionmaker[AsyncSession],
) -> None:
    feed_id, _ = await make_feed(sessions, unique("ran-out"))
    await send(sessions, feed_id, encoded(properties={"group-id": "s1"}))
    holder = SessionReceiver(sessions, watch, feed_id, None, "s1")
    await holder.open()
    async with sessions.begin() as db:
        await db.execute(
            update(CloudBusSession)
            .where(CloudBusSession.feed_id == feed_id, CloudBusSession.session_id == "s1")
            .values(locked_until=datetime.now(UTC) - timedelta(minutes=1))
        )
    with pytest.raises(LinkRefused) as refused:
        await holder.poll(1)
    assert refused.value.condition == SESSION_LOST
    await holder.close()
