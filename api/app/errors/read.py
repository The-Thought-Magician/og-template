"""What the owner's errors screens read and change. Every call runs in one transaction."""

import secrets
from datetime import datetime, timedelta
from typing import Any, cast
from urllib.parse import urlsplit
from uuid import UUID

from sqlalchemy import delete, select
from sqlalchemy.engine import CursorResult
from sqlalchemy.ext.asyncio import AsyncSession

from app.errors.settings_errors import ErrorsSettings
from app.errors.tables_errors import ErrorEvent, ErrorGroup, ErrorProject, ErrorRelease

PAGE = 50
RECENT = 20
STATUSES = ("open", "resolved", "ignored")


class Missing(Exception):
    """No such project or group. The text is safe to show."""


def dsn(public_url: str | None, key: str, number: int) -> str | None:
    """The DSN an SDK uses, from the public address of this server. None when it is not set."""
    if not public_url:
        return None
    parts = urlsplit(public_url)
    path = parts.path.rstrip("/")
    return f"{parts.scheme}://{key}@{parts.netloc}{path}/{number}"


def _like(text: str) -> str:
    escaped = text.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
    return f"%{escaped}%"


async def projects(session: AsyncSession) -> list[ErrorProject]:
    rows = await session.scalars(select(ErrorProject).order_by(ErrorProject.created_at))
    return list(rows)


async def create_project(session: AsyncSession, name: str, now: datetime) -> ErrorProject:
    project = ErrorProject(name=name, public_key=secrets.token_hex(16), created_at=now)
    session.add(project)
    await session.commit()
    return project


async def revoke_project(session: AsyncSession, project_id: UUID, now: datetime) -> None:
    project = await session.get(ErrorProject, project_id)
    if project is None:
        raise Missing("No project has that number.")
    project.revoked_at = project.revoked_at or now
    await session.commit()


async def groups(
    session: AsyncSession,
    project_id: UUID,
    *,
    status: str | None = None,
    release: str | None = None,
    text: str | None = None,
    before: datetime | None = None,
) -> tuple[list[ErrorGroup], datetime | None]:
    """A page of groups, newest first. The second value is the `before` for the next page."""
    query = select(ErrorGroup).where(ErrorGroup.project_id == project_id)
    if status:
        query = query.where(ErrorGroup.status == status)
    if release:
        query = query.where(ErrorGroup.last_release == release)
    if text:
        query = query.where(ErrorGroup.title.ilike(_like(text), escape="\\"))
    if before:
        query = query.where(ErrorGroup.last_seen < before)
    rows = list(await session.scalars(query.order_by(ErrorGroup.last_seen.desc()).limit(PAGE + 1)))
    if len(rows) > PAGE:
        return rows[:PAGE], rows[PAGE - 1].last_seen
    return rows, None


async def group(session: AsyncSession, group_id: UUID) -> tuple[ErrorGroup, list[ErrorEvent]]:
    found = await session.get(ErrorGroup, group_id)
    if found is None:
        raise Missing("No error group has that number.")
    events = await session.scalars(
        select(ErrorEvent)
        .where(ErrorEvent.group_id == group_id)
        .order_by(ErrorEvent.received_at.desc())
        .limit(RECENT)
    )
    return found, list(events)


async def set_status(session: AsyncSession, group_id: UUID, status: str) -> ErrorGroup:
    if status not in STATUSES:
        raise ValueError("The status must be open, resolved or ignored.")
    found = await session.get(ErrorGroup, group_id)
    if found is None:
        raise Missing("No error group has that number.")
    found.status = status
    await session.commit()
    return found


async def delete_group(session: AsyncSession, group_id: UUID) -> None:
    found = await session.get(ErrorGroup, group_id)
    if found is None:
        raise Missing("No error group has that number.")
    await session.delete(found)
    await session.commit()


async def releases(session: AsyncSession, project_id: UUID) -> list[str]:
    rows = await session.scalars(
        select(ErrorRelease.version)
        .where(ErrorRelease.project_id == project_id)
        .order_by(ErrorRelease.first_seen.desc())
        .limit(PAGE)
    )
    return list(rows)


async def forget_old(session: AsyncSession, settings: ErrorsSettings, now: datetime) -> int:
    """Removes the events older than the retention, then the groups left with none. Returns the
    number of events removed. Called by the worker."""
    cutoff = now - timedelta(days=settings.errors_retention_days)
    removed = cast(
        CursorResult[Any],
        await session.execute(delete(ErrorEvent).where(ErrorEvent.received_at < cutoff)),
    )
    await session.execute(
        delete(ErrorGroup).where(
            ErrorGroup.last_seen < cutoff,
            ~select(ErrorEvent.id).where(ErrorEvent.group_id == ErrorGroup.id).exists(),
        )
    )
    await session.commit()
    return int(removed.rowcount or 0)
