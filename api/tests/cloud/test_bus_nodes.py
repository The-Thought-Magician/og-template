"""The lock check of the bus nodes, on the database: a lock that ran out is not held."""

from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from app.cloud.bus.nodes import LEASE, holds
from app.cloud.topics import feeds
from app.cloud.topics.feeds import Taking
from app.config import Settings
from app.models import CloudFeed

CLOUD = "azure-servicebus"


@pytest.fixture
async def sessions(
    cloud_settings: Settings, tables: None
) -> AsyncIterator[async_sessionmaker[AsyncSession]]:
    engine = create_async_engine(cloud_settings.database_url)
    yield async_sessionmaker(engine, expire_on_commit=False)
    await engine.dispose()


async def test_a_lock_is_lost_once_it_runs_out_even_if_nobody_took_the_message_again(
    sessions: async_sessionmaker[AsyncSession],
) -> None:
    now = datetime.now(UTC)
    async with sessions.begin() as session:
        feed = CloudFeed(cloud=CLOUD, scope="", name="bus-lock-test")
        session.add(feed)
        await session.flush()
        feed_id = feed.id
        await feeds.put(session, feed_id, b"body", now=now, retention=timedelta(days=1))
        taken = await feeds.take(session, feed_id, Taking(lease=LEASE, limit=1), now)
        receipt = taken[0].receipt
        assert receipt is not None
    async with sessions.begin() as session:
        assert await holds(session, feed_id, receipt, now + timedelta(seconds=1))
        assert not await holds(session, feed_id, receipt, now + LEASE + timedelta(seconds=1))
