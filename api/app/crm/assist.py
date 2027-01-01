"""What the AI does in a CRM: it reads a pasted text into suggestions, and sums up a row's timeline
before a call. Nothing is saved here. The person ticks what to keep and saves it with the routes
of the CRM, and the model never picks an id: every answer is names and words."""

from datetime import date
from typing import Literal
from uuid import UUID

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.ai import ai_for, as_content
from app.auth import CurrentUser
from app.boards.access import find
from app.crm.scope import NO_NAME, crm_row, names_of
from app.crm.timeline import timeline_of
from app.db import Session
from app.inputs import TEXT_LENGTH
from app.models import CrmBook, CrmEntry, TableRow, Team

router = APIRouter(prefix="/api")

SUGGEST = (
    "Read the text in the content tag. Suggest the people, the company, the task and the stage "
    "that it names. Write nothing it does not say, and leave a field empty when the text does not "
    "give it."
)
BRIEF = (
    "Read the timeline in the content tag: the notes, calls, emails, meetings and stage moves of "
    "one person, company or deal, oldest first. Answer in two or three plain sentences what the "
    "person should know before the next call."
)
OFF = "The team's owner has not let the AI read its rows."
EMPTY = "Nothing is written on this yet."
# The newest lines of a timeline that go to the model, in characters.
TIMELINE_LIMIT = 60_000

Stage = Literal["New", "Talking", "Offer", "Won", "Lost"]


class Pasted(BaseModel):
    text: str = Field(min_length=1, max_length=TEXT_LENGTH)


class SuggestedPerson(BaseModel):
    name: str
    email: str | None = None
    phone: str | None = None
    company: str | None = None


class SuggestedCompany(BaseModel):
    name: str
    site: str | None = None


class SuggestedTask(BaseModel):
    text: str
    day: date | None = None


class Proposal(BaseModel):
    people: list[SuggestedPerson] = Field(default_factory=list)
    company: SuggestedCompany | None = None
    task: SuggestedTask | None = None
    stage: Stage | None = None


class Briefing(BaseModel):
    summary: str


def line_of(entry: CrmEntry, names: dict[UUID, str]) -> str:
    """One timeline line as the model reads it: the day, the row, the kind and the text."""
    when = entry.at.date().isoformat()
    row = names.get(entry.row_id, NO_NAME)
    return f"{when} {row} {entry.kind}: {entry.text}"


@router.post("/crm/{crm_id}/suggest")
async def suggest(
    crm_id: UUID, body: Pasted, request: Request, user: CurrentUser, session: Session
) -> Proposal:
    _, book, _ = await find(session, CrmBook, crm_id, user.id, "member")
    ai = await ai_for(request, session, user, book.team_id)
    return await ai.ask_json(Proposal, f"{SUGGEST}\n\n{as_content('text', body.text)}")


def newest_within(lines: list[str], limit: int) -> list[str]:
    """The newest lines that fit in `limit` characters with their line breaks, oldest first."""
    kept: list[str] = []
    size = 0
    for line in reversed(lines):
        size += len(line) + 1
        if size > limit:
            break
        kept.append(line)
    return list(reversed(kept))


async def briefing_prompt(session: AsyncSession, crm: CrmBook, row: TableRow) -> str | None:
    """The prompt for a briefing, or None when nothing is written on the row or its links yet."""
    entries = list(reversed(await timeline_of(session, crm, row)))
    if not entries:
        return None
    ids = list({row.id, *(entry.row_id for entry in entries)})
    rows = list(await session.scalars(select(TableRow).where(TableRow.id.in_(ids))))
    names = await names_of(session, rows)
    lines = "\n".join(newest_within([line_of(entry, names) for entry in entries], TIMELINE_LIMIT))
    name = names.get(row.id, NO_NAME)
    return f"{BRIEF}\n\n{as_content('name', name)}\n\n{as_content('timeline', lines)}"


@router.post("/crm/{crm_id}/rows/{row_id}/briefing")
async def briefing(
    crm_id: UUID, row_id: UUID, request: Request, user: CurrentUser, session: Session
) -> Briefing:
    crm, book, _ = await find(session, CrmBook, crm_id, user.id, "viewer")
    team = await session.get(Team, book.team_id)
    assert team is not None
    if not team.ai_reads_rows:
        raise HTTPException(403, OFF)
    row = await crm_row(session, crm, row_id)
    prompt = await briefing_prompt(session, crm, row)
    if prompt is None:
        return Briefing(summary=EMPTY)
    ai = await ai_for(request, session, user, book.team_id)
    return await ai.ask_json(Briefing, prompt)
