"""Writes one event and its group in one transaction. See api/app/errors/grouping.py for the keys.

A resend of the same event_id is stored once. A new event reopens a resolved group, and only the
newest events of each group are kept.
"""

from datetime import datetime
from uuid import UUID, uuid4

from sqlalchemy import case, delete, func, select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.errors.grouping import Record
from app.errors.tables_errors import ErrorEvent, ErrorGroup, ErrorRelease


async def save(
    session: AsyncSession, project_id: UUID, record: Record, keep: int, now: datetime
) -> bool:
    """Stores the event. False means the same event was stored before, so nothing changed."""
    if record.release:
        await session.execute(
            pg_insert(ErrorRelease)
            .values(project_id=project_id, version=record.release, first_seen=now)
            .on_conflict_do_nothing()
        )
    group_id = await _group(session, project_id, record, now)
    stored = await session.execute(
        pg_insert(ErrorEvent)
        .values(
            id=uuid4(),
            project_id=project_id,
            group_id=group_id,
            event_id=record.event_id,
            occurred_at=record.occurred_at,
            received_at=now,
            level=record.level,
            release=record.release,
            environment=record.environment,
            message=record.message,
            data=record.data,
            size=record.size,
        )
        .on_conflict_do_nothing(constraint="uq_error_events_event")
        .returning(ErrorEvent.id)
    )
    if stored.scalar_one_or_none() is None:
        # The count of the group went up in this transaction, so it is undone with it.
        await session.rollback()
        return False
    await _forget_extra(session, group_id, keep)
    await session.commit()
    return True


async def _group(session: AsyncSession, project_id: UUID, record: Record, now: datetime) -> UUID:
    insert = pg_insert(ErrorGroup).values(
        id=uuid4(),
        project_id=project_id,
        fingerprint=record.fingerprint,
        title=record.title,
        kind=record.kind,
        culprit=record.culprit,
        level=record.level,
        status="open",
        first_seen=now,
        last_seen=now,
        count=1,
        last_release=record.release,
    )
    excluded = insert.excluded
    upsert = insert.on_conflict_do_update(
        constraint="uq_error_groups_fingerprint",
        set_={
            "count": ErrorGroup.count + 1,
            "last_seen": func.greatest(ErrorGroup.last_seen, now),
            "title": record.title,
            "culprit": record.culprit,
            "level": record.level,
            "status": case((ErrorGroup.status == "resolved", "open"), else_=ErrorGroup.status),
            "last_release": func.coalesce(excluded.last_release, ErrorGroup.last_release),
        },
    ).returning(ErrorGroup.id)
    return (await session.execute(upsert)).scalar_one()


async def _forget_extra(session: AsyncSession, group_id: UUID, keep: int) -> None:
    newest = (
        select(ErrorEvent.id)
        .where(ErrorEvent.group_id == group_id)
        .order_by(ErrorEvent.received_at.desc())
        .limit(keep)
    )
    await session.execute(
        delete(ErrorEvent).where(ErrorEvent.group_id == group_id, ErrorEvent.id.not_in(newest))
    )
