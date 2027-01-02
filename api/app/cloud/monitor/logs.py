"""Log groups, streams and entries: write, read in pages, scan with a filter, and retention.

A part names its group by cloud, scope and name, as the other services do. A part decides when a
group is made and what its limits are. Text from a client never goes into SQL: a part turns its
query language into a `keep` function, which the scan calls on each chunk of rows.
"""

from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any, cast

from sqlalchemy import delete, insert, select, tuple_
from sqlalchemy.engine import CursorResult
from sqlalchemy.ext.asyncio import AsyncSession

from app.cloud.monitor.budget import MAX_PAGE, Budget
from app.cloud.monitor.common import Problem
from app.models import CloudLogEntry, CloudLogGroup, CloudLogStream

# Rows read from the database per step of a scan.
CHUNK = 500
# Entries removed per statement of retention, and statements per call, so one call ends.
PURGE_BATCH = 1000
PURGE_ROUNDS = 20

# A position in a group: the entry's time and its id. Parts seal it into a page token.
Cursor = tuple[datetime, int]
# Says, for each entry of a chunk, whether it is kept.
Keep = Callable[[list[CloudLogEntry]], Awaitable[list[bool]]]


@dataclass(frozen=True)
class Event:
    """One entry to write. `stream` is the stream's name, and '' is the default stream."""

    at: datetime
    body: str
    stream: str = ""
    fields: dict[str, Any] = field(default_factory=dict)
    severity: str | None = None
    insert_id: str | None = None

    def size(self) -> int:
        return len(self.body.encode("utf-8"))


async def find_group(
    session: AsyncSession, cloud: str, scope: str, name: str
) -> CloudLogGroup | None:
    statement = select(CloudLogGroup).where(
        CloudLogGroup.cloud == cloud, CloudLogGroup.scope == scope, CloudLogGroup.name == name
    )
    return (await session.execute(statement)).scalar_one_or_none()


async def ensure_group(
    session: AsyncSession,
    cloud: str,
    scope: str,
    name: str,
    *,
    settings: dict[str, Any] | None = None,
    retention_days: int | None = None,
) -> tuple[CloudLogGroup, bool]:
    """The group, made if it is not there. The flag tells whether it was made now."""
    group = await find_group(session, cloud, scope, name)
    if group is not None:
        return group, False
    group = CloudLogGroup(
        cloud=cloud,
        scope=scope,
        name=name,
        settings=settings or {},
        retention_days=retention_days,
    )
    session.add(group)
    await session.flush()
    return group, True


async def ensure_stream(session: AsyncSession, group: CloudLogGroup, name: str) -> CloudLogStream:
    statement = select(CloudLogStream).where(
        CloudLogStream.group_id == group.id, CloudLogStream.name == name
    )
    stream = (await session.execute(statement)).scalar_one_or_none()
    if stream is None:
        stream = CloudLogStream(group_id=group.id, name=name)
        session.add(stream)
        await session.flush()
    return stream


async def write(
    session: AsyncSession,
    group: CloudLogGroup,
    events: Sequence[Event],
    *,
    now: datetime,
    max_event: int,
    max_batch: int,
    per_event: int = 0,
) -> int:
    """Writes the events in one statement. Refuses one event over `max_event` bytes, or a batch
    whose bytes plus `per_event` for each event are over `max_batch`. Parts filter out the events
    they do not accept (too old, too far ahead) before they call this."""
    total = 0
    for event in events:
        size = event.size()
        if size > max_event:
            raise Problem("too_large", f"An event is larger than {max_event} bytes.")
        total += size + per_event
    if total > max_batch:
        raise Problem("too_large", f"The events together are larger than {max_batch} bytes.")
    streams: dict[str, int] = {}
    rows: list[dict[str, Any]] = []
    for event in events:
        if event.stream not in streams:
            streams[event.stream] = (await ensure_stream(session, group, event.stream)).id
        rows.append(
            {
                "group_id": group.id,
                "stream_id": streams[event.stream],
                "at": event.at,
                "received_at": now,
                "body": event.body,
                "fields": event.fields,
                "severity": event.severity,
                "insert_id": event.insert_id,
            }
        )
    if rows:
        await session.execute(insert(CloudLogEntry), rows)
    return len(rows)


def cursor_of(entry: CloudLogEntry) -> Cursor:
    return entry.at, entry.id


async def page(
    session: AsyncSession,
    group: CloudLogGroup,
    *,
    limit: int,
    start: datetime | None = None,
    end: datetime | None = None,
    after: Cursor | None = None,
    newest_first: bool = False,
) -> list[CloudLogEntry]:
    """Entries in time order (newest first when asked), after the cursor. `end` is exclusive."""
    statement = select(CloudLogEntry).where(CloudLogEntry.group_id == group.id)
    if start is not None:
        statement = statement.where(CloudLogEntry.at >= start)
    if end is not None:
        statement = statement.where(CloudLogEntry.at < end)
    if after is not None:
        moment = tuple_(CloudLogEntry.at, CloudLogEntry.id)
        if newest_first:
            statement = statement.where(moment < tuple_(*after))
        else:
            statement = statement.where(moment > tuple_(*after))
    if newest_first:
        statement = statement.order_by(CloudLogEntry.at.desc(), CloudLogEntry.id.desc())
    else:
        statement = statement.order_by(CloudLogEntry.at.asc(), CloudLogEntry.id.asc())
    statement = statement.limit(min(limit, MAX_PAGE))
    return list((await session.execute(statement)).scalars().all())


async def scan(
    session: AsyncSession,
    group: CloudLogGroup,
    keep: Keep,
    budget: Budget,
    *,
    limit: int,
    start: datetime | None = None,
    end: datetime | None = None,
    after: Cursor | None = None,
    newest_first: bool = False,
) -> tuple[list[CloudLogEntry], Cursor | None]:
    """Reads entries in chunks, keeps those `keep` accepts, and stops at `limit` kept entries.

    Returns the kept entries and the cursor to continue from, or None when the rows are used up.
    Every row read counts against the budget, so a filter that keeps little cannot read forever.
    """
    kept: list[CloudLogEntry] = []
    cursor = after
    while True:
        rows = await page(
            session,
            group,
            limit=CHUNK,
            start=start,
            end=end,
            after=cursor,
            newest_first=newest_first,
        )
        if not rows:
            return kept, None
        budget.read_rows(len(rows))
        flags = await keep(rows)
        for index, (row, accepted) in enumerate(zip(rows, flags, strict=True)):
            cursor = cursor_of(row)
            if accepted:
                budget.keep(len(row.body.encode("utf-8")))
                kept.append(row)
            if len(kept) == limit:
                more = index < len(rows) - 1 or len(rows) == CHUNK
                return kept, cursor if more else None
        if len(rows) < CHUNK:
            return kept, None


async def remove_expired(
    session: AsyncSession,
    now: datetime,
    *,
    batch: int = PURGE_BATCH,
    rounds: int = PURGE_ROUNDS,
) -> int:
    """Removes entries older than their group's retention, `batch` at a time, at most `rounds`
    times for each group. A group with no retention keeps its entries."""
    removed = 0
    groups = await session.execute(
        select(CloudLogGroup).where(CloudLogGroup.retention_days.is_not(None))
    )
    for group in groups.scalars().all():
        cutoff = now - timedelta(days=group.retention_days or 0)
        oldest = (
            select(CloudLogEntry.id)
            .where(CloudLogEntry.group_id == group.id, CloudLogEntry.at < cutoff)
            .limit(batch)
        )
        for _ in range(rounds):
            result = cast(
                CursorResult[Any],
                await session.execute(delete(CloudLogEntry).where(CloudLogEntry.id.in_(oldest))),
            )
            count = result.rowcount or 0
            removed += count
            if count < batch:
                break
    return removed
