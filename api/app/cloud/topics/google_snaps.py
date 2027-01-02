"""Pub/Sub snapshots: what a subscription had unacked when the snapshot was made, and a seek back.

A snapshot is a feed row named `snapshot:<id>`. It keeps its own copies of the backlog, since an
acked message leaves the subscription (unless the subscription keeps acked messages), so a seek
works without keeping the subscription's acked messages. The copies expire with the snapshot,
at the earlier of 7 days from now and 7 days after the oldest unacked message was published.
"""

from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.cloud.call import Call
from app.cloud.topics import feeds
from app.cloud.topics import google_values as v
from app.models import CloudFeed, CloudFeedMessage

SNAPSHOT = "snapshot:"
LIFE = timedelta(days=7)
HOUR = timedelta(hours=1)
WEEK = 7 * 24 * 3600.0


def _full_sub(project: str, sub: str) -> str:
    return f"projects/{project}/subscriptions/{sub}"


def _unacked(sub_id: int) -> Any:
    return select(CloudFeedMessage).where(
        CloudFeedMessage.feed_id == sub_id, CloudFeedMessage.acked_at.is_(None)
    )


async def capture(
    call: Call, project: str, sub: CloudFeed, name: str, labels: dict[str, str]
) -> CloudFeed:
    """Makes the snapshot. A backlog so old that the snapshot ends within an hour is refused."""
    backlog = list(await call.session.scalars(_unacked(sub.id)))
    oldest = min((row.sent_at for row in backlog), default=call.now)
    until = min(call.now + LIFE, oldest + LIFE)
    if until - call.now < HOUR:
        raise v.precondition("The backlog is too old for a snapshot: it expires in under an hour.")
    row = CloudFeed(
        cloud="google",
        scope=project,
        name=SNAPSHOT + name,
        settings={
            "kind": "snapshot",
            "topic": sub.settings["topic"],
            "subscription": _full_sub(project, sub.name),
            "expire": v.stamp(until),
            "until": until.timestamp(),
            "at": call.now.timestamp(),
            "labels": labels,
        },
    )
    call.session.add(row)
    await call.session.flush()
    for held in backlog:
        call.session.add(
            CloudFeedMessage(
                feed_id=row.id,
                message_id=held.message_id,
                body=held.body,
                attributes=dict(held.attributes),
                order_key=held.order_key,
                visible_at=call.now,
                expires_at=until,
                sent_at=held.sent_at,
            )
        )
    await call.session.flush()
    return row


def is_live(row: CloudFeed, now: datetime) -> bool:
    return float(row.settings.get("until", 0)) > now.timestamp()


async def live(call: Call, project: str, name: str) -> CloudFeed | None:
    """The snapshot row when it exists and has not expired. An expired one is not found."""
    row = await feeds.feed(call.session, "google", project, SNAPSHOT + name)
    if row is None or not is_live(row, call.now):
        return None
    return row


def _unack(row: CloudFeedMessage, now: datetime) -> None:
    row.acked_at = None
    row.visible_at = now
    row.receipt = None
    row.attempts = 0


async def restore(call: Call, sub: CloudFeed, snap: CloudFeed) -> None:
    """Puts the subscription back to the snapshot: its backlog at that time is unacked again, and
    what came after it is unacked. Messages the snapshot does not hold and that came before it
    are acked, as they were by then."""
    session: AsyncSession = call.session
    now = call.now
    at = datetime.fromtimestamp(float(snap.settings["at"]), UTC)
    retention = timedelta(seconds=float(sub.settings.get("retention", WEEK)))
    copies = {
        row.message_id: row
        for row in await session.scalars(
            select(CloudFeedMessage).where(CloudFeedMessage.feed_id == snap.id)
        )
    }
    have: set[Any] = set()
    rows = await session.scalars(select(CloudFeedMessage).where(CloudFeedMessage.feed_id == sub.id))
    for row in rows:
        have.add(row.message_id)
        if row.message_id in copies or row.sent_at >= at:
            _unack(row, now)
        elif row.acked_at is None:
            await session.delete(row)
    for message_id, copy in copies.items():
        if message_id not in have:
            session.add(
                CloudFeedMessage(
                    feed_id=sub.id,
                    message_id=message_id,
                    body=copy.body,
                    attributes=dict(copy.attributes),
                    order_key=copy.order_key,
                    visible_at=now,
                    expires_at=copy.sent_at + retention,
                    sent_at=copy.sent_at,
                )
            )
    await session.flush()


async def expire_snapshots(session: AsyncSession, now: datetime) -> None:
    """Removes the snapshots that have ended, with their copies. Run by the background loop."""
    found = await session.scalars(
        select(CloudFeed).where(CloudFeed.cloud == "google", CloudFeed.name.startswith(SNAPSHOT))
    )
    for row in found:
        if not is_live(row, now):
            await session.delete(row)
