"""Feeds: a message waits until a reader takes it, hides it for a lease, and is settled with the
receipt of that taking. Every cloud's own names and numbers are passed in by its part.

A taken message keeps its row. Its `receipt` is new each time it is taken, so only the last
receipt settles it. Rows are locked with FOR UPDATE SKIP LOCKED, so two readers never hold the
same message, and nobody waits on a lock.
"""

from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID, uuid4

from sqlalchemy import and_, delete, func, select, update
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import aliased

from app.models import CloudFeed, CloudFeedMessage

# Wakes the readers who wait on a feed. The payload is the feed id.
FEED_CHANNEL = "cloud_feed"
DEAD_FROM = "dead_from"
# The feed setting that keeps acknowledged messages, in seconds. Pub/Sub's retained messages.
RETAIN_KEY = "retain_seconds"


@dataclass(frozen=True)
class Taking:
    """How a reader takes messages. `ordered` lets one message per order key go at a time, and
    `one_batch` gives a channel to one reader at a time, as Oracle's FIFO queues do."""

    lease: timedelta
    limit: int
    channel: str | None = None
    ordered: bool = False
    one_batch: bool = False
    # The deliveries allowed before the message is dead-lettered. None for no limit.
    max_attempts: int | None = None
    dead_feed_id: int | None = None
    # Properties the message gets when it is dead-lettered for its deliveries, such as a reason.
    dead_properties: dict[str, str] = field(default_factory=dict)


@dataclass(frozen=True)
class Taken:
    """A message as a reader needs it, copied out before its transaction ends."""

    id: int
    message_id: UUID
    body: bytes
    attributes: dict[str, Any]
    order_key: str | None
    channel: str | None
    receipt: UUID
    attempts: int
    sent_at: datetime


def taken(row: CloudFeedMessage) -> Taken:
    if row.receipt is None:
        raise ValueError("Only a message that was taken has a receipt.")
    return Taken(
        id=row.id,
        message_id=row.message_id,
        body=row.body,
        attributes=dict(row.attributes),
        order_key=row.order_key,
        channel=row.channel,
        receipt=row.receipt,
        attempts=row.attempts,
        sent_at=row.sent_at,
    )


def allowed(prefix: str | None, name: str) -> bool:
    """Whether a key with this name prefix may see the name. No prefix sees no name, as for
    the other clouds, and an empty prefix sees every name."""
    return prefix is not None and name.startswith(prefix)


async def feed(session: AsyncSession, cloud: str, scope: str, name: str) -> CloudFeed | None:
    found = await session.execute(
        select(CloudFeed).where(
            CloudFeed.cloud == cloud, CloudFeed.scope == scope, CloudFeed.name == name
        )
    )
    return found.scalar_one_or_none()


async def put(
    session: AsyncSession,
    feed_id: int,
    body: bytes,
    *,
    now: datetime,
    retention: timedelta,
    delay: timedelta = timedelta(0),
    attributes: dict[str, Any] | None = None,
    order_key: str | None = None,
    channel: str | None = None,
    dedup_id: str | None = None,
) -> CloudFeedMessage:
    """Adds a message. It can be taken after `delay`, and is removed after `retention`.

    `dedup_id` is stored and not checked here: a part that dedups keeps its own record for its
    window, since a settled message leaves no row behind."""
    row = CloudFeedMessage(
        feed_id=feed_id,
        body=body,
        attributes=attributes or {},
        order_key=order_key,
        channel=channel,
        dedup_id=dedup_id,
        visible_at=now + delay,
        expires_at=now + retention,
        sent_at=now,
    )
    session.add(row)
    await session.flush()
    # Delivered when the transaction commits, so a reader never wakes for a message not yet there.
    await session.execute(select(func.pg_notify(FEED_CHANNEL, str(feed_id))))
    return row


def retain(feed: CloudFeed) -> timedelta | None:
    """How long an acknowledged message is kept, or None when it is removed at once."""
    seconds = feed.settings.get(RETAIN_KEY)
    if isinstance(seconds, bool) or not isinstance(seconds, int | float) or seconds <= 0:
        return None
    return timedelta(seconds=float(seconds))


async def exhausted(session: AsyncSession, feed_id: int, taking: Taking, now: datetime) -> None:
    """Dead-letters the ready messages whose deliveries are used up. A session reader calls it
    too, because its messages are taken by session, not by this sweep's own query."""
    if taking.max_attempts is None:
        return
    found = await session.execute(
        select(CloudFeedMessage)
        .where(
            CloudFeedMessage.feed_id == feed_id,
            CloudFeedMessage.acked_at.is_(None),
            CloudFeedMessage.visible_at <= now,
            CloudFeedMessage.attempts >= taking.max_attempts,
        )
        .with_for_update(skip_locked=True)
    )
    for row in found.scalars():
        await _dead_letter(session, row, taking, now)


async def _dead_letter(
    session: AsyncSession, row: CloudFeedMessage, taking: Taking, now: datetime
) -> None:
    """Moves the message to the dead letter feed, or removes it when there is none."""
    if taking.dead_feed_id is None:
        await session.delete(row)
        return
    row.attributes = {**row.attributes, **taking.dead_properties, DEAD_FROM: str(row.feed_id)}
    row.feed_id = taking.dead_feed_id
    row.receipt = None
    row.attempts = 0
    row.visible_at = now


def _eligible(feed_id: int, taking: Taking, now: datetime) -> Any:
    row = CloudFeedMessage
    older = aliased(CloudFeedMessage)
    busy = aliased(CloudFeedMessage)
    clauses = [
        row.feed_id == feed_id,
        row.acked_at.is_(None),
        row.visible_at <= now,
        row.expires_at > now,
    ]
    if taking.channel is not None:
        clauses.append(row.channel == taking.channel)
    if taking.ordered:
        # Only the oldest message of a key can go, so a message not yet settled holds back the rest.
        clauses.append(
            ~select(older.id)
            .where(
                older.feed_id == row.feed_id,
                older.order_key == row.order_key,
                older.id < row.id,
                older.acked_at.is_(None),
                older.expires_at > now,
            )
            .exists()
        )
    if taking.one_batch:
        clauses.append(
            ~select(busy.id)
            .where(
                busy.feed_id == row.feed_id,
                busy.channel == row.channel,
                busy.receipt.is_not(None),
                busy.visible_at > now,
            )
            .exists()
        )
    return clauses


async def take(
    session: AsyncSession, feed_id: int, taking: Taking, now: datetime
) -> list[CloudFeedMessage]:
    """Takes up to `taking.limit` messages: each is hidden for the lease, gets a new receipt, and
    counts one more delivery."""
    if taking.one_batch:
        # A taker sees another's lease only after that taker commits, so two of them could both
        # see the channel free. This lock makes the feed's batch takers go one at a time.
        await session.execute(select(func.pg_advisory_xact_lock(feed_id)))
    await exhausted(session, feed_id, taking, now)
    found = await session.execute(
        select(CloudFeedMessage)
        .where(*_eligible(feed_id, taking, now))
        .order_by(CloudFeedMessage.id)
        .limit(taking.limit)
        .with_for_update(skip_locked=True)
    )
    rows = list(found.scalars())
    for row in rows:
        row.visible_at = now + taking.lease
        row.receipt = uuid4()
        row.attempts += 1
    return rows


async def _held(session: AsyncSession, feed_id: int, receipt: UUID) -> CloudFeedMessage | None:
    """The message, when this receipt is the one its last taking gave out."""
    found = await session.execute(
        select(CloudFeedMessage)
        .where(CloudFeedMessage.feed_id == feed_id, CloudFeedMessage.receipt == receipt)
        .with_for_update()
    )
    return found.scalar_one_or_none()


async def _keep(session: AsyncSession, feed_id: int) -> timedelta | None:
    feed = await session.get(CloudFeed, feed_id)
    return None if feed is None else retain(feed)


async def ack(
    session: AsyncSession, feed_id: int, receipt: UUID, now: datetime | None = None
) -> bool:
    """Settles the message: removed, or kept for the feed's retention when it has one. False when
    this receipt is not the latest one of its message."""
    row = await _held(session, feed_id, receipt)
    if row is None:
        return False
    await _settle(session, row, await _keep(session, feed_id), now or datetime.now(UTC))
    return True


async def _settle(
    session: AsyncSession, row: CloudFeedMessage, keep: timedelta | None, now: datetime
) -> None:
    """Removes an acknowledged message, or keeps it for `keep` so a seek can bring it back."""
    if keep is None:
        await session.delete(row)
        return
    row.acked_at = now
    row.receipt = None
    row.expires_at = now + keep


async def seek(session: AsyncSession, feed_id: int, when: datetime, now: datetime) -> None:
    """Moves the feed to `when`, as Pub/Sub's seek does: messages sent before it count as
    acknowledged, and later ones are ready again, kept ones included. What was removed does not
    come back. Leases end, so every receipt stops working."""
    keep = await _keep(session, feed_id)
    before = and_(
        CloudFeedMessage.feed_id == feed_id,
        CloudFeedMessage.sent_at < when,
        CloudFeedMessage.acked_at.is_(None),
    )
    if keep is None:
        await session.execute(delete(CloudFeedMessage).where(before))
    else:
        await session.execute(
            update(CloudFeedMessage)
            .where(before)
            .values(acked_at=now, receipt=None, expires_at=now + keep)
        )
    values: dict[str, Any] = {"acked_at": None, "receipt": None, "visible_at": now}
    if keep is not None:
        values["expires_at"] = func.greatest(CloudFeedMessage.expires_at, now + keep)
    after = and_(CloudFeedMessage.feed_id == feed_id, CloudFeedMessage.sent_at >= when)
    await session.execute(update(CloudFeedMessage).where(after).values(**values))
    await session.execute(select(func.pg_notify(FEED_CHANNEL, str(feed_id))))


async def change(
    session: AsyncSession,
    feed_id: int,
    receipt: UUID,
    *,
    wait: timedelta,
    now: datetime,
    rotate: bool = False,
) -> CloudFeedMessage | None:
    """Hides the message for `wait` from now: 0 makes it ready at once, and a larger value
    extends the lease. With `rotate`, the message gets a new receipt and the old one stops
    working, as in Azure. Returns the message, whose receipt is the one to use next."""
    row = await _held(session, feed_id, receipt)
    if row is None:
        return None
    row.visible_at = now + wait
    if rotate:
        row.receipt = uuid4()
    return row


async def expire(session: AsyncSession, now: datetime) -> None:
    """Removes the messages whose retention is over. Run by the background loop."""
    await session.execute(delete(CloudFeedMessage).where(CloudFeedMessage.expires_at <= now))


async def next_visible(session: AsyncSession, feed_id: int, now: datetime) -> datetime | None:
    """When the next hidden message of the feed comes back, for a reader who waits."""
    found = await session.execute(
        select(func.min(CloudFeedMessage.visible_at)).where(
            CloudFeedMessage.feed_id == feed_id,
            CloudFeedMessage.acked_at.is_(None),
            CloudFeedMessage.visible_at > now,
        )
    )
    return found.scalar_one_or_none()
