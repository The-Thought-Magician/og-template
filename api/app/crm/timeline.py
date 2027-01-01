"""The timeline of a CRM row: notes, calls, emails, meetings and stage moves on a person, company or
deal. A row's timeline also shows the rows it links to, so a deal shows its people and company, and
a company shows its people and deals."""

from datetime import UTC, datetime
from typing import Literal
from uuid import UUID

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth import CurrentUser
from app.boards.access import find
from app.crm.scope import NO_NAME, crm_row, names_of, neighbours, people_names, person_text
from app.db import Session
from app.inputs import Comment, Due
from app.live_changes import BookTeller
from app.meetings.access import find as find_meeting
from app.models import CrmBook, CrmEntry, TableRow

router = APIRouter(prefix="/api")

TIMELINE_LIMIT = 200
NEEDS_TEXT = "Write what happened."
NEEDS_MEETING = "Pick the meeting to put on the timeline."
ONLY_MEETING = "Only a meeting can name a meeting."
NOT_SHARED = "Pick a meeting that is shared with this team."
NO_LINE = "No such line in this CRM."
NOT_CHANGEABLE = "Only notes, calls, emails and meetings can be changed or removed."
NOT_YOURS = "Only who wrote a line, or an owner, can change it."
CHANGEABLE = ("note", "call", "email", "meeting")


class Named(BaseModel):
    id: UUID
    name: str


class NewEntry(BaseModel):
    kind: Literal["note", "call", "email", "meeting"]
    text: Comment | None = None
    when: Due | None = None
    meeting: UUID | None = None


class EntryChange(BaseModel):
    text: Comment | None = None
    when: Due | None = None


class Entry(BaseModel):
    id: UUID
    kind: str
    text: str
    days: int | None
    at: datetime
    by: str
    mine: bool
    row: Named
    meeting: Named | None


async def shown_entries(
    session: AsyncSession, entries: list[CrmEntry], viewer: UUID
) -> list[Entry]:
    """The entries with the names of their rows and people, and whether `viewer` wrote each one. The
    text of a meeting is the title it had when it was put on the timeline, so a meeting that is no
    longer shared still reads the same for the team, and nothing more of it is shown."""
    rows = list(
        await session.scalars(
            select(TableRow).where(TableRow.id.in_(list({e.row_id for e in entries})))
        )
    )
    names = await names_of(session, rows)
    users = await people_names(session, {e.user_id for e in entries if e.user_id is not None})
    return [
        Entry(
            id=entry.id,
            kind=entry.kind,
            text=entry.text,
            days=entry.days,
            at=entry.at,
            by=person_text(users, entry.user_id),
            mine=entry.user_id == viewer,
            row=Named(id=entry.row_id, name=names.get(entry.row_id, NO_NAME)),
            meeting=None
            if entry.meeting_id is None
            else Named(id=entry.meeting_id, name=entry.text),
        )
        for entry in entries
    ]


@router.post("/crm/{crm_id}/rows/{row_id}/entries", status_code=201)
async def add_entry(
    crm_id: UUID,
    row_id: UUID,
    body: NewEntry,
    user: CurrentUser,
    session: Session,
    tell: BookTeller,
) -> Entry:
    crm, book, _ = await find(session, CrmBook, crm_id, user.id, "member")
    row = await crm_row(session, crm, row_id)
    if body.kind == "meeting":
        if body.meeting is None:
            raise HTTPException(422, NEEDS_MEETING)
        meeting = await find_meeting(session, body.meeting, user.id)
        if meeting.team_id != book.team_id:
            raise HTTPException(422, NOT_SHARED)
        entry = CrmEntry(
            crm_id=crm.id,
            row_id=row.id,
            kind="meeting",
            text=meeting.title,
            meeting_id=meeting.id,
            user_id=user.id,
            at=body.when.astimezone(UTC) if body.when else meeting.started_at,
        )
    else:
        if body.text is None:
            raise HTTPException(422, NEEDS_TEXT)
        if body.meeting is not None:
            raise HTTPException(422, ONLY_MEETING)
        entry = CrmEntry(
            crm_id=crm.id,
            row_id=row.id,
            kind=body.kind,
            text=body.text,
            user_id=user.id,
            at=body.when.astimezone(UTC) if body.when else datetime.now(UTC),
        )
    session.add(entry)
    await session.flush()
    shown = (await shown_entries(session, [entry], user.id))[0]
    await session.commit()
    tell(book.team_id, book.id)
    return shown


async def own_line(
    session: AsyncSession, crm: CrmBook, user_id: UUID, role: str, line_id: UUID
) -> CrmEntry:
    """A line of this CRM that the person may change: a note, call, email or meeting they wrote,
    or any of them for an owner. Stage moves and joins are kept as they happened."""
    entry = await session.scalar(
        select(CrmEntry).where(CrmEntry.id == line_id, CrmEntry.crm_id == crm.id)
    )
    if entry is None:
        raise HTTPException(404, NO_LINE)
    if entry.kind not in CHANGEABLE:
        raise HTTPException(409, NOT_CHANGEABLE)
    if role != "owner" and entry.user_id != user_id:
        raise HTTPException(403, NOT_YOURS)
    return entry


@router.post("/crm/{crm_id}/entries/{entry_id}")
async def change_entry(
    crm_id: UUID,
    entry_id: UUID,
    body: EntryChange,
    user: CurrentUser,
    session: Session,
    tell: BookTeller,
) -> Entry:
    crm, book, role = await find(session, CrmBook, crm_id, user.id, "member")
    entry = await own_line(session, crm, user.id, role, entry_id)
    if body.text is not None:
        entry.text = body.text
    if body.when is not None:
        entry.at = body.when.astimezone(UTC)
    await session.flush()
    shown = (await shown_entries(session, [entry], user.id))[0]
    await session.commit()
    tell(book.team_id, book.id)
    return shown


@router.delete("/crm/{crm_id}/entries/{entry_id}", status_code=204)
async def remove_entry(
    crm_id: UUID,
    entry_id: UUID,
    user: CurrentUser,
    session: Session,
    tell: BookTeller,
) -> None:
    crm, book, role = await find(session, CrmBook, crm_id, user.id, "member")
    entry = await own_line(session, crm, user.id, role, entry_id)
    await session.delete(entry)
    await session.commit()
    tell(book.team_id, book.id)


async def timeline_of(session: AsyncSession, crm: CrmBook, row: TableRow) -> list[CrmEntry]:
    """The newest entries of a row and of the rows it links to, at most 200."""
    ids = [row.id, *await neighbours(session, row)]
    found = await session.scalars(
        select(CrmEntry)
        .where(CrmEntry.crm_id == crm.id, CrmEntry.row_id.in_(ids))
        .order_by(CrmEntry.at.desc(), CrmEntry.id)
        .limit(TIMELINE_LIMIT)
    )
    return list(found)


@router.get("/crm/{crm_id}/rows/{row_id}/timeline")
async def show_timeline(
    crm_id: UUID, row_id: UUID, user: CurrentUser, session: Session
) -> list[Entry]:
    crm, _, _ = await find(session, CrmBook, crm_id, user.id, "viewer")
    row = await crm_row(session, crm, row_id)
    return await shown_entries(session, await timeline_of(session, crm, row), user.id)
