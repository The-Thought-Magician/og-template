"""A long poll of a feed. It takes what is ready, or waits until a NOTIFY says a message came, the
next hidden message comes back, or the wait ends. No database connection is held while it waits:
each look opens its own transaction, as the queue's receive does in app/cloud/server.py.

The server passes its own `watch` (its signals), so this module does not import the server.
"""

import asyncio
from collections.abc import Callable, Hashable
from contextlib import AbstractContextManager
from datetime import UTC, datetime

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.cloud.topics import feeds

Watch = Callable[[Hashable], AbstractContextManager[asyncio.Event]]
Sessions = async_sessionmaker[AsyncSession]
# The key a feed's waiters are filed under, apart from the queues' integer keys.
FEED = "feed"


def feed_key(feed_id: int) -> tuple[str, int]:
    return (FEED, feed_id)


async def poll(
    sessions: Sessions,
    watch: Watch,
    feed_id: int,
    taking: feeds.Taking,
    wait: float,
) -> list[feeds.Taken]:
    """Takes up to `taking.limit` messages, waiting up to `wait` seconds for some."""
    loop = asyncio.get_running_loop()
    deadline = loop.time() + wait
    # Watched before the first look, so a message sent in between is not missed.
    with watch(feed_key(feed_id)) as woken:
        while True:
            woken.clear()
            async with sessions.begin() as session:
                now = datetime.now(UTC)
                rows = await feeds.take(session, feed_id, taking, now)
                found = [feeds.taken(row) for row in rows]
                following = None if found else await feeds.next_visible(session, feed_id, now)
            left = deadline - loop.time()
            if found or left <= 0:
                return found
            if following is not None:
                left = min(left, (following - datetime.now(UTC)).total_seconds())
            try:
                await asyncio.wait_for(woken.wait(), max(0.0, left))
            except TimeoutError:
                pass
