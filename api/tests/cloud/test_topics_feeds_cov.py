"""Feeds: a message used up with no dead letter feed is removed, a change with a receipt that is
not held changes nothing, and a message that was never taken has no receipt to hand out."""

from datetime import timedelta
from uuid import uuid4

import pytest

from app.cloud.topics import feeds
from app.models import CloudFeedMessage

from .test_topics_base import LEASE, NOW, Sessions, ack, new_feed, put, take
from .test_topics_base import sessions as sessions


async def test_a_message_used_up_with_no_dead_feed_is_removed(sessions: Sessions) -> None:
    feed_id = await new_feed(sessions)
    await put(sessions, feed_id, b"bad")
    taking = feeds.Taking(lease=timedelta(seconds=1), limit=10, max_attempts=1)
    assert len(await take(sessions, feed_id, taking, NOW)) == 1
    assert await take(sessions, feed_id, taking, NOW + timedelta(seconds=2)) == []
    later = feeds.Taking(lease=LEASE, limit=10)
    assert await take(sessions, feed_id, later, NOW + timedelta(hours=1)) == []


async def test_a_change_with_a_receipt_that_is_not_held_changes_nothing(
    sessions: Sessions,
) -> None:
    feed_id = await new_feed(sessions)
    await put(sessions, feed_id)
    taking = feeds.Taking(lease=LEASE, limit=10)
    [got] = await take(sessions, feed_id, taking)
    async with sessions.begin() as session:
        row = await feeds.change(session, feed_id, uuid4(), wait=timedelta(0), now=NOW, rotate=True)
    assert row is None
    assert await ack(sessions, feed_id, got.receipt) is True


def test_a_message_that_was_never_taken_has_no_receipt_to_hand_out() -> None:
    never_taken = CloudFeedMessage(receipt=None)
    with pytest.raises(ValueError, match="Only a message that was taken has a receipt"):
        feeds.taken(never_taken)
