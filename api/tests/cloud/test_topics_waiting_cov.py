"""The long poll: it wakes when a hidden message comes back before its wait ends, and it returns
what it took rather than waiting on, once a message is found."""

import time
from datetime import UTC, datetime, timedelta

from app.cloud.topics import feeds, waiting

from .test_topics_base import Sessions, new_feed, put, take, watching
from .test_topics_base import sessions as sessions


async def test_a_long_poll_wakes_when_a_hidden_message_comes_back_before_its_wait_ends(
    sessions: Sessions,
) -> None:
    feed_id = await new_feed(sessions)
    await put(sessions, feed_id, b"again", now=datetime.now(UTC))
    short = feeds.Taking(lease=timedelta(seconds=0.3), limit=10)
    assert len(await take(sessions, feed_id, short, datetime.now(UTC))) == 1
    taking = feeds.Taking(lease=timedelta(seconds=30), limit=10)
    started = time.monotonic()
    got = await waiting.poll(sessions, watching, feed_id, taking, wait=5)
    assert [row.body for row in got] == [b"again"]
    assert time.monotonic() - started < 4
