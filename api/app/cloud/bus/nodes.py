"""The nodes of queues and subscriptions: what a link does with the rows of its feed.

A node keeps no state of its own. Each call reads and writes the database in its own
transaction, so two links never share a message: the feed takes rows with SKIP LOCKED.
A receiver waits on the server's signal for its feed, so it holds no connection while it waits.

A settlement is one of four things: accepted completes the message, rejected dead-letters it,
a modified delivery abandons it (or defers it when it is undeliverable here), and released
makes it ready again. Property changes that come with a settlement are kept with the message
as attributes, and each is a name prefixed with PROPERTY, so it becomes an application property.
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from contextlib import AbstractContextManager
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID

from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.cloud.bus import ACCEPTED, Delivery, Link, Outcome, forwarding
from app.cloud.bus.batch import MAX_BATCH_BYTES, batch_bytes
from app.cloud.bus.codec import (
    Timestamp,
    UInt,
    ULong,
    decode_message,
    restamp,
)
from app.cloud.topics import duplicates, feeds
from app.cloud.topics.feeds import FEED_CHANNEL, Taking
from app.cloud.topics.waiting import feed_key
from app.models import CloudFeed, CloudFeedMessage, CloudTopic

# The cloud name of bus feeds and topics, and of their duplicate records.
CLOUD = "azure-servicebus"
# Service Bus defaults that the client docs give: a 1 minute lock and 10 deliveries.
LEASE = timedelta(minutes=1)
MAX_ATTEMPTS = 10
# A message without a time to live gets this one. Not confirmed against Azure, and capped below.
DEFAULT_TTL = timedelta(days=14)
MAX_TTL = timedelta(days=3650)
# The most messages one take gives, whatever the client's credit says.
MAX_BATCH = 256
# A receiver re-checks at least this often, in case a wake-up was missed.
IDLE_WAIT = 30.0
# A lock is at most five minutes, as the client docs give. A window is at most one day.
MAX_LEASE = timedelta(minutes=5)
MAX_DUPLICATE_WINDOW = timedelta(days=1)
DEFAULT_DUPLICATE_WINDOW = timedelta(minutes=10)
SCHEDULED = "x-opt-scheduled-enqueue-time"
UNAUTHORIZED = "amqp:unauthorized-access"
LIMIT = "amqp:resource-limit-exceeded"
NOT_FOUND = "amqp:not-found"
# The attributes that are application properties of the message. The prefix is stripped.
PROPERTY = "p:"
# A deferred message waits at this time, so no take finds it, and a sequence receive does.
DEFERRED_AT = datetime(9999, 12, 31, tzinfo=UTC)
TTL_REASON = "TTLExpiredException"
TTL_DESCRIPTION = "The message expired while it waited."
# The reason a message gets when its deliveries are used up, as Azure's dead letter says.
MAX_REASON = "MaxDeliveryCountExceeded"
MAX_DESCRIPTION = "Message could not be consumed after the maximum number of delivery attempts."
REASON = "DeadLetterReason"
REASON_DESCRIPTION = "DeadLetterErrorDescription"
Watch = Callable[[object], AbstractContextManager[asyncio.Event]]


@dataclass(frozen=True)
class Policy:
    """What the entity's settings ask of a receiver: the lock, the deliveries allowed, and
    whether the client takes messages settled (receive and delete)."""

    lease: timedelta = LEASE
    max_attempts: int = MAX_ATTEMPTS
    settled: bool = False
    # Azure's default: expired messages are dropped, and only an entity that asks for it keeps
    # them in its dead letter queue.
    dead_on_expiry: bool = False


DEFAULT_POLICY = Policy()


def policy_of(settings: dict[str, Any]) -> Policy:
    """Reads the lock duration and the maximum delivery count from an entity's settings.

    The key names `lock_seconds` and `max_delivery_count` are set by the entities part. Not
    confirmed against Azure's own names.
    """
    seconds = _number(settings.get("lock_seconds"), LEASE.total_seconds())
    lease = min(max(timedelta(seconds=seconds), timedelta(seconds=1)), MAX_LEASE)
    attempts = int(_number(settings.get("max_delivery_count"), MAX_ATTEMPTS))
    dead = settings.get("dead_letter_on_expiry") is True
    return Policy(lease=lease, max_attempts=max(1, attempts), dead_on_expiry=dead)


def duplicate_window(settings: dict[str, Any]) -> timedelta | None:
    """How long a message id is remembered, or None when the entity does not detect duplicates.

    Reads `requires_duplicate_detection` and `duplicate_window_seconds` from the settings.
    """
    if settings.get("requires_duplicate_detection") is not True:
        return None
    default = DEFAULT_DUPLICATE_WINDOW.total_seconds()
    seconds = _number(settings.get("duplicate_window_seconds"), default)
    return min(max(timedelta(seconds=seconds), timedelta(seconds=1)), MAX_DUPLICATE_WINDOW)


def _number(value: Any, default: float) -> float:
    if isinstance(value, bool) or not isinstance(value, int | float):
        return default
    return value


class Timed:
    """A node that ends its link when the token that opened the link ends."""

    # True when the wire calls `open` after the broker has returned the node, because that call
    # may wait. The wire runs it in a task, so the read loop is not held.
    opens_later = False

    def __init__(self) -> None:
        self._timer: asyncio.Task[None] | None = None

    def arm(self, link: Link, expires: datetime) -> None:
        self._timer = asyncio.create_task(_end_at(link, expires))

    async def close(self) -> None:
        # The timer can be the task that ends the link, so it does not cancel itself.
        if self._timer is not None and self._timer is not asyncio.current_task():
            self._timer.cancel()


async def _end_at(link: Link, expires: datetime) -> None:
    await asyncio.sleep(max(0.0, (expires - datetime.now(UTC)).total_seconds()))
    await link.detach(UNAUTHORIZED, "The token for this link has ended.")


def ms_time(moment: datetime) -> Timestamp:
    """An AMQP timestamp: milliseconds since the Unix epoch."""
    return Timestamp(int(moment.timestamp() * 1000))


@dataclass(frozen=True)
class Prepared:
    """A message the client sent, with what the broker needs from its header and annotations."""

    raw: bytes
    retention: timedelta
    delay: timedelta
    dedup: str | None
    session: str | None


def prepare(raw: bytes, now: datetime, default_ttl: timedelta | None = None) -> Prepared:
    """Reads a message as sent. A message that does not decode raises CodecError.

    A message with no time to live gets `default_ttl`, which is the entity's default.
    """
    decoded = decode_message(raw)
    message_id = decoded.properties.get("message-id")
    group = decoded.properties.get("group-id")
    return Prepared(
        raw=raw,
        retention=_ttl(decoded.header.get("ttl"), default_ttl),
        delay=_delay(decoded.annotations.get(SCHEDULED), now),
        dedup=None if message_id is None else str(message_id),
        session=None if group is None else str(group),
    )


async def store(
    db: AsyncSession, feed_id: int, item: Prepared, now: datetime, payload: bytes | None = None
) -> CloudFeedMessage:
    """Adds one prepared message to a feed. A scheduled one is marked, so it can be cancelled."""
    row = await feeds.put(
        db,
        feed_id,
        item.raw if payload is None else payload,
        now=now,
        retention=item.retention,
        delay=item.delay,
        dedup_id=item.dedup,
    )
    row.session_id = item.session
    if item.delay > timedelta(0):
        row.settings = {"scheduled": True}
    return row


class Sender(Timed):
    """Sends to a queue, or to every subscription of a topic that is active.

    For a topic, `matcher` decides what each subscription gets: it is called with the session, the
    subscription's feed and the message, and returns the messages that fit, after each rule's
    action. Without a matcher every subscription gets the message as it was sent.
    """

    requests = False

    def __init__(
        self,
        sessions: async_sessionmaker[AsyncSession],
        feed_id: int = 0,
        topic_id: int | None = None,
        owner: str = "",
        window: timedelta | None = None,
        matcher: forwarding.Matcher | None = None,
        default_ttl: timedelta | None = None,
        allowed: forwarding.Allowed | None = None,
    ) -> None:
        super().__init__()
        self._sessions = sessions
        self._feed_id = feed_id
        self._topic_id = topic_id
        self._owner = owner
        self._window = window
        self._matcher = matcher
        self._default_ttl = default_ttl
        # The names a forward may reach: the key's prefix decides them. None reaches any name.
        self._allowed: forwarding.Allowed = allowed or (lambda name: True)

    async def send(self, message: bytes, settled: bool) -> Outcome:
        return await self._put([message])

    async def send_batch(self, messages: list[bytes], settled: bool) -> Outcome:
        if batch_bytes(messages) > MAX_BATCH_BYTES:
            return Outcome("rejected", LIMIT, "The batch is bigger than the limit.")
        return await self._put(messages)

    async def _put(self, messages: list[bytes]) -> Outcome:
        # A message that does not decode raises CodecError here, and the wire rejects it.
        now = datetime.now(UTC)
        prepared = [prepare(raw, now, self._default_ttl) for raw in messages]
        async with self._sessions.begin() as session:
            for item in prepared:
                targets = await self._targets(session, item.raw)
                if targets is None:
                    # The queue was deleted after the link opened, and Azure refuses a send to it.
                    return Outcome("rejected", NOT_FOUND, "The messaging entity is not found.")
                if await self._duplicate(session, item, now):
                    # A duplicate is accepted and dropped, as Azure does.
                    continue
                for feed_id, payload in targets:
                    await store(session, feed_id, item, now, payload)
                    await touch_feed(session, feed_id, now)
            if self._topic_id is not None:
                await touch_topic(session, self._topic_id, now)
        return ACCEPTED

    async def _duplicate(self, session: AsyncSession, item: Prepared, now: datetime) -> bool:
        if self._window is None or item.dedup is None:
            return False
        return await duplicates.seen(
            session, CLOUD, self._owner, item.dedup, now + self._window, now
        )

    async def _targets(self, session: AsyncSession, raw: bytes) -> list[tuple[int, bytes]] | None:
        """The feeds that keep the message, with the copy each one keeps. Forwarding decides the
        last hop: a feed with forward_to passes the message on instead of keeping it. None when
        the queue is gone."""
        if self._topic_id is not None:
            return await forwarding.fan_out(
                session, self._topic_id, raw, self._matcher, allowed=self._allowed
            )
        feed = await session.get(CloudFeed, self._feed_id)
        if feed is None:
            return None
        return await forwarding.route(session, feed, raw, self._matcher, allowed=self._allowed)


class Receiver(Timed):
    """Receives from a queue or a subscription: peek-lock, or receive and delete.

    A taken message is held for its lease, and it is settled with the receipt of that taking.
    """

    requests = False

    def __init__(
        self,
        sessions: async_sessionmaker[AsyncSession],
        watch: Watch,
        feed_id: int,
        dead_feed_id: int | None,
        policy: Policy = DEFAULT_POLICY,
    ) -> None:
        super().__init__()
        self._sessions = sessions
        self._watch = watch
        self._feed_id = feed_id
        self._dead_feed_id = dead_feed_id
        self._policy = policy

    async def take(self, credit: int) -> list[Delivery]:
        """Waits until there is a message, then gives up to `credit` of them."""
        # Watched before the first look, so a message sent in between is not missed.
        with self._watch(feed_key(self._feed_id)) as woken:
            while True:
                woken.clear()
                batch, following = await self._look(credit)
                if batch:
                    return batch
                await _wait(woken, following)

    async def poll(self, credit: int) -> list[Delivery]:
        """What is ready now, without a wait. A drain uses this."""
        batch, _ = await self._look(credit)
        return batch

    async def _look(self, credit: int) -> tuple[list[Delivery], datetime | None]:
        async with self._sessions.begin() as session:
            now = datetime.now(UTC)
            await touch_feed(session, self._feed_id, now)
            await _dead_by_ttl(
                session, self._feed_id, self._dead_feed_id, now, self._policy.dead_on_expiry
            )
            rows = await feeds.take(session, self._feed_id, self._taking(credit), now)
            batch = [_delivery(row) for row in rows]
            if self._policy.settled:
                # Receive and delete: the message leaves the feed as it is handed out.
                for row in rows:
                    assert row.receipt is not None
                    await feeds.ack(session, self._feed_id, row.receipt, now)
                return batch, None
            following = None
            if not batch:
                following = await feeds.next_visible(session, self._feed_id, now)
        return batch, following

    def _taking(self, credit: int) -> Taking:
        return Taking(
            lease=self._policy.lease,
            limit=min(max(1, credit), MAX_BATCH),
            max_attempts=self._policy.max_attempts,
            dead_feed_id=self._dead_feed_id,
            dead_properties=_properties({REASON: MAX_REASON, REASON_DESCRIPTION: MAX_DESCRIPTION}),
        )

    async def settle(self, delivery: Delivery, outcome: Outcome) -> None:
        if self._policy.settled:
            # A receive and delete link has nothing to settle: the message is gone already.
            return
        receipt = UUID(bytes_le=delivery.tag)
        async with self._sessions.begin() as session:
            now = datetime.now(UTC)
            if not await holds(session, self._feed_id, receipt, now):
                # The lock ran out, so the message is no longer this reader's to settle.
                return
            await apply(session, self._feed_id, self._dead_feed_id, receipt, outcome, now)


async def holds(session: AsyncSession, feed_id: int, receipt: UUID, now: datetime) -> bool:
    """Whether this receipt still holds its message: its lock has not run out.

    A lock that ran out is lost even when no reader has taken the message again yet, so a
    renewal or a settlement after that time must fail.
    """
    found = await session.execute(
        select(CloudFeedMessage.id).where(
            CloudFeedMessage.feed_id == feed_id,
            CloudFeedMessage.receipt == receipt,
            CloudFeedMessage.visible_at > now,
        )
    )
    return found.first() is not None


async def apply(
    session: AsyncSession,
    feed_id: int,
    dead_feed_id: int | None,
    receipt: UUID,
    outcome: Outcome,
    now: datetime,
) -> bool:
    """Settles a held message the way the client asked. Every settlement here ends the lock."""
    if outcome.state == "accepted":
        return await feeds.ack(session, feed_id, receipt, now)
    if outcome.state == "rejected":
        reason = str(outcome.info.get(REASON, ""))
        description = str(outcome.info.get(REASON_DESCRIPTION, outcome.description))
        return await dead_letter(session, feed_id, receipt, dead_feed_id, now, reason, description)
    if outcome.state == "modified" and outcome.undeliverable:
        return await defer(session, feed_id, receipt, now, outcome.changes)
    if outcome.state in ("modified", "released"):
        return await abandon(session, feed_id, receipt, now, outcome.changes)
    return False


async def abandon(
    session: AsyncSession,
    feed_id: int,
    receipt: UUID,
    now: datetime,
    changes: dict[str, Any] | None = None,
) -> bool:
    """Makes a held message ready at once, and wakes the readers who wait on its feed."""
    row = await feeds.change(session, feed_id, receipt, wait=timedelta(0), now=now)
    if row is None:
        return False
    if changes:
        row.attributes = {**row.attributes, **_properties(changes)}
    # A change does not notify by itself, so the waiting readers are told here.
    await session.execute(select(func.pg_notify(FEED_CHANNEL, str(feed_id))))
    return True


async def defer(
    session: AsyncSession,
    feed_id: int,
    receipt: UUID,
    now: datetime,
    changes: dict[str, Any] | None = None,
) -> bool:
    """Sets a held message aside. No take finds it again; only a receive by its sequence number."""
    row = await _row(session, feed_id, receipt)
    if row is None:
        return False
    if changes:
        row.attributes = {**row.attributes, **_properties(changes)}
    row.visible_at = DEFERRED_AT
    row.receipt = None
    return True


async def dead_letter(
    session: AsyncSession,
    feed_id: int,
    receipt: UUID,
    dead_feed_id: int | None,
    now: datetime,
    reason: str = "",
    description: str = "",
) -> bool:
    """Moves a held message to the dead letter feed, with its reason and description. When the
    feed has no dead letter feed, the message is removed."""
    row = await _row(session, feed_id, receipt)
    if row is None:
        return False
    if dead_feed_id is None:
        await session.delete(row)
        return True
    row.attributes = {
        **row.attributes,
        **_properties({REASON: reason, REASON_DESCRIPTION: description}),
        feeds.DEAD_FROM: str(feed_id),
    }
    _move(row, dead_feed_id, now)
    await session.execute(select(func.pg_notify(FEED_CHANNEL, str(dead_feed_id))))
    return True


# An entity's activity clock is its updated_at. A send, a receive or a call moves it on, but at
# most once a minute, so a busy entity does not write on every call.
TOUCH_EVERY = timedelta(minutes=1)


async def touch_feed(db: AsyncSession, feed_id: int, now: datetime) -> None:
    await db.execute(
        update(CloudFeed)
        .where(CloudFeed.id == feed_id, CloudFeed.updated_at < now - TOUCH_EVERY)
        .values(updated_at=now)
    )


async def touch_topic(db: AsyncSession, topic_id: int, now: datetime) -> None:
    await db.execute(
        update(CloudTopic)
        .where(CloudTopic.id == topic_id, CloudTopic.updated_at < now - TOUCH_EVERY)
        .values(updated_at=now)
    )


async def _dead_by_ttl(
    session: AsyncSession,
    feed_id: int,
    dead_feed_id: int | None,
    now: datetime,
    dead_on_expiry: bool = False,
) -> None:
    """Ends the messages whose time to live is over: moves them to the dead letter feed when the
    entity keeps them there, and drops them otherwise."""
    found = await session.execute(
        select(CloudFeedMessage)
        .where(
            CloudFeedMessage.feed_id == feed_id,
            CloudFeedMessage.acked_at.is_(None),
            CloudFeedMessage.expires_at <= now,
        )
        .with_for_update(skip_locked=True)
    )
    expired = list(found.scalars())
    if dead_feed_id is None or not dead_on_expiry:
        for row in expired:
            await session.delete(row)
        return
    for row in expired:
        row.attributes = {
            **row.attributes,
            **_properties({REASON: TTL_REASON, REASON_DESCRIPTION: TTL_DESCRIPTION}),
            feeds.DEAD_FROM: str(feed_id),
        }
        _move(row, dead_feed_id, now)
        # A dead letter keeps for the default time, so it does not expire the moment it arrives.
        row.expires_at = now + DEFAULT_TTL
    if expired:
        await session.execute(select(func.pg_notify(FEED_CHANNEL, str(dead_feed_id))))


def _move(row: CloudFeedMessage, feed_id: int, now: datetime) -> None:
    row.feed_id = feed_id
    row.receipt = None
    row.attempts = 0
    row.visible_at = now


async def _row(session: AsyncSession, feed_id: int, receipt: UUID) -> CloudFeedMessage | None:
    found = await session.execute(
        select(CloudFeedMessage)
        .where(CloudFeedMessage.feed_id == feed_id, CloudFeedMessage.receipt == receipt)
        .with_for_update()
    )
    return found.scalar_one_or_none()


def _properties(values: dict[str, Any]) -> dict[str, Any]:
    return {PROPERTY + name: value for name, value in values.items()}


async def _wait(woken: asyncio.Event, following: datetime | None) -> None:
    """Waits for a wake-up, or until the next hidden message comes back, or the idle time."""
    wait = IDLE_WAIT
    if following is not None:
        wait = min(wait, max(0.0, (following - datetime.now(UTC)).total_seconds()))
    try:
        await asyncio.wait_for(woken.wait(), wait)
    except TimeoutError:
        pass


def stamped(row: CloudFeedMessage, *, counted: bool = True) -> bytes:
    """The message as the client gets it: the bytes as sent, plus the parts the broker sets.

    The header, the delivery annotations and the message annotations are changed, and the body
    and the other sections are copied as they were sent.
    """
    annotations: dict[str, Any] = {
        "x-opt-sequence-number": ULong(row.id),
        "x-opt-enqueued-time": ms_time(row.sent_at),
    }
    if row.receipt is not None:
        annotations["x-opt-locked-until"] = ms_time(row.visible_at)
    application = {
        name[len(PROPERTY) :]: value
        for name, value in row.attributes.items()
        if name.startswith(PROPERTY)
    }
    header = {"delivery-count": UInt(max(0, row.attempts - 1))} if counted else None
    return restamp(
        row.body,
        header=header,
        annotations=annotations,
        application=application or None,
    )


def _delivery(row: CloudFeedMessage) -> Delivery:
    # The delivery tag is the lock token as 16 bytes, the GUID the SDK reads from it.
    assert row.receipt is not None
    return Delivery(tag=row.receipt.bytes_le, payload=stamped(row))


def _ttl(milliseconds: Any, fallback: timedelta | None) -> timedelta:
    if isinstance(milliseconds, bool) or not isinstance(milliseconds, int) or milliseconds <= 0:
        return fallback or DEFAULT_TTL
    return min(timedelta(milliseconds=milliseconds), MAX_TTL)


def ttl_of(settings: dict[str, Any]) -> timedelta | None:
    """The entity's default time to live. None when the entity sets none, so the sender's own
    default applies. A setting of None means forever, which is the longest the bus keeps."""
    if "default_ttl_seconds" not in settings:
        return None
    seconds = settings["default_ttl_seconds"]
    if seconds is None:
        return MAX_TTL
    asked = timedelta(seconds=_number(seconds, DEFAULT_TTL.total_seconds()))
    return min(max(asked, timedelta(seconds=1)), MAX_TTL)


def _delay(value: Any, now: datetime) -> timedelta:
    """How long a scheduled message waits before it can be taken. Zero when it is not scheduled."""
    if isinstance(value, bool) or not isinstance(value, int):
        return timedelta(0)
    try:
        moment = datetime.fromtimestamp(value / 1000, UTC)
    except (OverflowError, OSError, ValueError):
        return timedelta(0)
    return max(timedelta(0), moment - now)


__all__ = [
    "CLOUD",
    "DEFERRED_AT",
    "LEASE",
    "Policy",
    "Prepared",
    "Receiver",
    "Sender",
    "Timed",
    "abandon",
    "apply",
    "dead_letter",
    "defer",
    "DEFAULT_POLICY",
    "duplicate_window",
    "holds",
    "ms_time",
    "policy_of",
    "prepare",
    "stamped",
    "store",
    "ttl_of",
]
