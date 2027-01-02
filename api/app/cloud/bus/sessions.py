"""Sessions: messages that belong together, read in order, by one reader at a time.

A message is in a session when its AMQP properties name a group id, which is the session id. A
reader accepts a session by id, or the next free one, and holds it under a lock with its own
token. Only the reader that holds the lock sees the session's messages, and it sees them in
the order they were sent: a message that is still held blocks the ones after it. The lock ends
when it runs out, when the reader's link ends, or when the reader is refused its renewal.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from uuid import UUID, uuid4

from sqlalchemy import func, select, union
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.cloud.bus import Delivery, LinkRefused
from app.cloud.bus.nodes import (
    DEFAULT_POLICY,
    DEFERRED_AT,
    Policy,
    Receiver,
    Watch,
    _dead_by_ttl,
    _delivery,
    _wait,
    touch_feed,
)
from app.cloud.topics import feeds
from app.cloud.topics.waiting import feed_key
from app.models import CloudBusSession, CloudFeedMessage

SESSION_FILTER = "com.microsoft:session-filter"
SESSION_LOST = "com.microsoft:session-lock-lost"
SESSION_UNAVAILABLE = "com.microsoft:session-cannot-be-locked"
LOCKED_UNTIL = "com.microsoft:locked-until-utc"
# .NET ticks, 100 nanoseconds each, counted from 0001-01-01 to the Unix epoch.
TICKS_AT_EPOCH = 621355968000000000
TICKS_PER_MILLISECOND = 10000
MAX_SESSION_BATCH = 256
# How long a link that asks for the next free session waits for one. Azure's wait is not read
# from its sources, so this is our choice, and the owner can change it.
ACCEPT_WAIT = timedelta(seconds=60)


def ticks_of(moment: datetime) -> int:
    """The lock time in the form the client reads: .NET ticks, as a long."""
    return TICKS_AT_EPOCH + int(moment.timestamp() * 1000) * TICKS_PER_MILLISECOND


async def accept(
    db: AsyncSession,
    feed_id: int,
    wanted: str | None,
    now: datetime,
    lease: timedelta,
    token: UUID,
) -> str | None:
    """Locks a session for `token`: the one asked for, or the next free one. None when the lock
    cannot be had, because another reader holds it or no session is free."""
    session_id = wanted if wanted is not None else await _next_free(db, feed_id, now)
    if session_id is None:
        return None
    row = await _locked_row(db, feed_id, session_id)
    if row.locked_until is not None and row.locked_until > now:
        return None
    row.locked_until = now + lease
    row.lock_token = token
    await db.flush()
    return session_id


async def _locked_row(db: AsyncSession, feed_id: int, session_id: str) -> CloudBusSession:
    """The session's row, locked for this transaction, and made first when it is new. Two readers
    that make it at once both insert: the second insert does nothing, and both then lock one row."""
    await db.execute(
        pg_insert(CloudBusSession)
        .values(feed_id=feed_id, session_id=session_id)
        .on_conflict_do_nothing()
    )
    row = await db.get(CloudBusSession, (feed_id, session_id), with_for_update=True)
    assert row is not None
    return row


async def _next_free(db: AsyncSession, feed_id: int, now: datetime) -> str | None:
    """The session with the oldest waiting message, among those no reader holds."""
    held = select(CloudBusSession.session_id).where(
        CloudBusSession.feed_id == feed_id, CloudBusSession.locked_until > now
    )
    found = await db.execute(
        select(CloudFeedMessage.session_id)
        .where(
            CloudFeedMessage.feed_id == feed_id,
            CloudFeedMessage.session_id.is_not(None),
            CloudFeedMessage.acked_at.is_(None),
            CloudFeedMessage.expires_at > now,
            CloudFeedMessage.visible_at < DEFERRED_AT,
            ~CloudFeedMessage.session_id.in_(held),
        )
        .group_by(CloudFeedMessage.session_id)
        .order_by(func.min(CloudFeedMessage.id))
        .limit(1)
    )
    return found.scalar_one_or_none()


async def renew(
    db: AsyncSession, feed_id: int, session_id: str, lease: timedelta, now: datetime
) -> datetime | None:
    """Extends a lock that has not run out. None when it has run out, or nobody holds it."""
    row = await db.get(CloudBusSession, (feed_id, session_id), with_for_update=True)
    if row is None or row.locked_until is None or row.locked_until <= now:
        return None
    row.locked_until = now + lease
    return row.locked_until


async def release(db: AsyncSession, feed_id: int, session_id: str, token: UUID) -> None:
    row = await db.get(CloudBusSession, (feed_id, session_id), with_for_update=True)
    if row is not None and row.lock_token == token:
        row.locked_until = None
        row.lock_token = None
        # A link that waits for the next free session is woken by the release.
        await db.execute(select(func.pg_notify(feeds.FEED_CHANNEL, str(feed_id))))


async def holds_session(
    db: AsyncSession, feed_id: int, session_id: str, token: UUID, now: datetime
) -> bool:
    row = await db.get(CloudBusSession, (feed_id, session_id))
    return (
        row is not None
        and row.lock_token == token
        and row.locked_until is not None
        and row.locked_until > now
    )


async def get_state(db: AsyncSession, feed_id: int, session_id: str) -> bytes | None:
    row = await db.get(CloudBusSession, (feed_id, session_id))
    return None if row is None else row.state


async def set_state(db: AsyncSession, feed_id: int, session_id: str, state: bytes | None) -> None:
    row = await _locked_row(db, feed_id, session_id)
    row.state = state
    row.state_changed = datetime.now(UTC)


async def session_ids(
    db: AsyncSession, feed_id: int, since: datetime | None, skip: int, top: int, now: datetime
) -> list[str]:
    """One page of session ids in order. Without `since`: the sessions with an active message or
    a stored state. With it: the sessions whose state was set after it."""
    if since is not None:
        found = select(CloudBusSession.session_id).where(
            CloudBusSession.feed_id == feed_id, CloudBusSession.state_changed > since
        )
    else:
        active = select(CloudFeedMessage.session_id).where(
            CloudFeedMessage.feed_id == feed_id,
            CloudFeedMessage.session_id.is_not(None),
            CloudFeedMessage.acked_at.is_(None),
            CloudFeedMessage.expires_at > now,
        )
        stored = select(CloudBusSession.session_id).where(
            CloudBusSession.feed_id == feed_id, CloudBusSession.state.is_not(None)
        )
        found = union(active, stored)
    ids = found.subquery()
    rows = await db.scalars(
        select(ids.c.session_id).order_by(ids.c.session_id).offset(skip).limit(top)
    )
    return list(rows)


async def _session_rows(
    db: AsyncSession, feed_id: int, session_id: str, credit: int, lease: timedelta, now: datetime
) -> list[CloudFeedMessage]:
    """Takes the session's messages in order, up to `credit`, and stops at the first held one."""
    found = await db.execute(
        select(CloudFeedMessage)
        .where(
            CloudFeedMessage.feed_id == feed_id,
            CloudFeedMessage.session_id == session_id,
            CloudFeedMessage.acked_at.is_(None),
            CloudFeedMessage.expires_at > now,
            CloudFeedMessage.visible_at < DEFERRED_AT,
        )
        .order_by(CloudFeedMessage.id)
        .limit(max(1, min(credit, MAX_SESSION_BATCH)))
        .with_for_update()
    )
    taken: list[CloudFeedMessage] = []
    for row in list(found.scalars()):
        if row.visible_at > now:
            break
        row.visible_at = now + lease
        row.receipt = uuid4()
        row.attempts += 1
        taken.append(row)
    return taken


async def _session_next_visible(
    db: AsyncSession, feed_id: int, session_id: str, now: datetime
) -> datetime | None:
    found = await db.execute(
        select(func.min(CloudFeedMessage.visible_at)).where(
            CloudFeedMessage.feed_id == feed_id,
            CloudFeedMessage.session_id == session_id,
            CloudFeedMessage.acked_at.is_(None),
            CloudFeedMessage.visible_at > now,
            CloudFeedMessage.visible_at < DEFERRED_AT,
        )
    )
    return found.scalar_one_or_none()


class SessionReceiver(Receiver):
    """A receiver of one session. `open` locks the session before the link is answered."""

    # The wire runs `open` in its own task, because a link for the next free session may wait.
    opens_later = True

    def __init__(
        self,
        sessions: async_sessionmaker[AsyncSession],
        watch: Watch,
        feed_id: int,
        dead_feed_id: int | None,
        wanted: str | None,
        policy: Policy = DEFAULT_POLICY,
    ) -> None:
        super().__init__(sessions, watch, feed_id, dead_feed_id, policy)
        self._wanted = wanted
        self._token = uuid4()
        self._session_id: str | None = None
        self._locked_until: datetime | None = None

    @property
    def accepted_session(self) -> tuple[str, int] | None:
        """The session the link accepted, and its lock time in ticks, for the attach reply."""
        if self._session_id is None or self._locked_until is None:
            return None
        return self._session_id, ticks_of(self._locked_until)

    async def open(self) -> None:
        """Locks the session the link asks for. A link for the next free session waits for one, up
        to ACCEPT_WAIT, and a link for one session that is held is refused at once. No database
        connection is held during the wait."""
        deadline = datetime.now(UTC) + ACCEPT_WAIT
        while True:
            with self._watch(feed_key(self._feed_id)) as woken:
                woken.clear()
                locked = await self._accept_now()
                if locked is not None:
                    self._session_id, self._locked_until = locked
                    return
                if self._wanted is not None or datetime.now(UTC) >= deadline:
                    raise LinkRefused(SESSION_UNAVAILABLE, "No session can be locked now.")
                await _wait(woken, deadline)

    async def _accept_now(self) -> tuple[str, datetime] | None:
        async with self._sessions.begin() as db:
            now = datetime.now(UTC)
            chosen = await accept(
                db, self._feed_id, self._wanted, now, self._policy.lease, self._token
            )
        return None if chosen is None else (chosen, now + self._policy.lease)

    async def _look(self, credit: int) -> tuple[list[Delivery], datetime | None]:
        if self._session_id is None:
            raise LinkRefused(SESSION_LOST, "No session is held on this link.")
        session_id = self._session_id
        async with self._sessions.begin() as db:
            now = datetime.now(UTC)
            await touch_feed(db, self._feed_id, now)
            if not await holds_session(db, self._feed_id, session_id, self._token, now):
                raise LinkRefused(SESSION_LOST, "The session lock ran out.")
            await _dead_by_ttl(
                db, self._feed_id, self._dead_feed_id, now, self._policy.dead_on_expiry
            )
            # A session's message past its deliveries is dead-lettered, as a queue's is.
            await feeds.exhausted(db, self._feed_id, self._taking(credit), now)
            rows = await _session_rows(
                db, self._feed_id, session_id, credit, self._policy.lease, now
            )
            batch = [_delivery(row) for row in rows]
            following = None
            if not batch:
                following = await _session_next_visible(db, self._feed_id, session_id, now)
        return batch, following

    async def close(self) -> None:
        if self._session_id is not None:
            async with self._sessions.begin() as db:
                await release(db, self._feed_id, self._session_id, self._token)
        await super().close()


__all__ = [
    "LOCKED_UNTIL",
    "SESSION_FILTER",
    "SESSION_LOST",
    "SESSION_UNAVAILABLE",
    "SessionReceiver",
    "accept",
    "get_state",
    "holds_session",
    "release",
    "renew",
    "set_state",
    "ticks_of",
]
