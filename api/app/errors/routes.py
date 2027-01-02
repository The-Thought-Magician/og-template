"""The errors screens' calls. Every route answers 404 to anyone but the owner, and 404 when off."""

from datetime import UTC, datetime
from typing import Annotated, Any, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, ConfigDict, Field

from app.auth import Token, current_user
from app.config import AppSettings, Settings
from app.db import Session
from app.errors import read
from app.errors.tables_errors import ErrorEvent, ErrorGroup, ErrorProject
from app.models import User

router = APIRouter(prefix="/api/errors")


async def require_owner(session: Session, settings: AppSettings, token: Token = None) -> User:
    try:
        user = await current_user(session, token)
    except HTTPException:
        user = None
    owner = settings.owner
    if user is None or not owner or user.email != owner or user.email_confirmed_at is None:
        raise HTTPException(404, "Not Found")
    return user


Owner = Annotated[User, Depends(require_owner)]


class NewProject(BaseModel):
    # Spaces at the ends go first, so that a name of only spaces is refused as empty.
    model_config = ConfigDict(str_strip_whitespace=True)
    name: str = Field(min_length=1, max_length=120)


class Status(BaseModel):
    status: Literal["open", "resolved", "ignored"]


def _project(project: ErrorProject, settings: Settings) -> dict[str, Any]:
    return {
        "id": str(project.id),
        "name": project.name,
        "dsn": read.dsn(settings.errors_public_url, project.public_key, project.number),
        "created_at": project.created_at.isoformat(),
        "revoked_at": project.revoked_at.isoformat() if project.revoked_at else None,
    }


def _group(found: ErrorGroup) -> dict[str, Any]:
    return {
        "id": str(found.id),
        "title": found.title,
        "kind": found.kind,
        "culprit": found.culprit,
        "level": found.level,
        "status": found.status,
        "count": found.count,
        "first_seen": found.first_seen.isoformat(),
        "last_seen": found.last_seen.isoformat(),
        "last_release": found.last_release,
    }


def _event(event: ErrorEvent) -> dict[str, Any]:
    return {
        "id": str(event.id),
        "event_id": event.event_id,
        "occurred_at": event.occurred_at.isoformat(),
        "received_at": event.received_at.isoformat(),
        "level": event.level,
        "release": event.release,
        "environment": event.environment,
        "message": event.message,
        "data": event.data,
    }


def _missing(error: read.Missing) -> HTTPException:
    return HTTPException(404, str(error))


@router.get("/projects")
async def list_projects(_: Owner, session: Session, settings: AppSettings) -> list[dict[str, Any]]:
    return [_project(project, settings) for project in await read.projects(session)]


@router.post("/projects", status_code=201)
async def make_project(
    _: Owner, body: NewProject, session: Session, settings: AppSettings
) -> dict[str, Any]:
    project = await read.create_project(session, body.name.strip(), datetime.now(UTC))
    return _project(project, settings)


@router.post("/projects/{project_id}/revoke", status_code=204)
async def revoke(_: Owner, project_id: UUID, session: Session) -> None:
    try:
        await read.revoke_project(session, project_id, datetime.now(UTC))
    except read.Missing as error:
        raise _missing(error) from error


@router.get("/projects/{project_id}/groups")
async def list_groups(
    _: Owner,
    project_id: UUID,
    session: Session,
    status: str | None = None,
    release: str | None = None,
    q: Annotated[str | None, Query(max_length=200)] = None,
    before: datetime | None = None,
) -> dict[str, Any]:
    if status and status not in read.STATUSES:
        raise HTTPException(400, "The status must be open, resolved or ignored.")
    found, next_before = await read.groups(
        session, project_id, status=status, release=release, text=q, before=before
    )
    return {
        "groups": [_group(item) for item in found],
        "next": next_before.isoformat() if next_before else None,
    }


@router.get("/projects/{project_id}/releases")
async def list_releases(_: Owner, project_id: UUID, session: Session) -> list[str]:
    return await read.releases(session, project_id)


@router.get("/groups/{group_id}")
async def show_group(_: Owner, group_id: UUID, session: Session) -> dict[str, Any]:
    try:
        found, events = await read.group(session, group_id)
    except read.Missing as error:
        raise _missing(error) from error
    return {"group": _group(found), "events": [_event(event) for event in events]}


@router.patch("/groups/{group_id}")
async def change_status(_: Owner, group_id: UUID, body: Status, session: Session) -> dict[str, Any]:
    try:
        found = await read.set_status(session, group_id, body.status)
    except read.Missing as error:
        raise _missing(error) from error
    return _group(found)


@router.delete("/groups/{group_id}", status_code=204)
async def remove_group(_: Owner, group_id: UUID, session: Session) -> None:
    try:
        await read.delete_group(session, group_id)
    except read.Missing as error:
        raise _missing(error) from error
