"""Meetings: the list, a meeting, its title, sharing with a team, stopping, and deleting it.

A meeting is private to its owner until it is shared with one team. Its members read it; only
the owner changes, shares, stops or deletes it.
"""

from datetime import datetime, timedelta
from uuid import UUID

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, Field
from sqlalchemy import or_, select

from app.ai import ai_for
from app.auth import CurrentUser
from app.config import AppSettings
from app.db import Session
from app.files import try_delete
from app.inputs import Title
from app.meetings.access import find
from app.meetings.jobs import start_writing, stuck, write_when_ready
from app.meetings.notes import Notes, When, Who, clean, parts_done
from app.meetings.setup import missing, sentence
from app.models import Meeting, MeetingCard, MeetingPart, TeamMember
from app.teams import find_team

router = APIRouter(prefix="/api")

LIST_LIMIT = 200
# A day of recording, the most a meeting can say it ran.
MAX_SECONDS = 86_400
NOT_RECORDING = "This meeting has stopped. Its parts can no longer be sent."
ALREADY_STOPPED = "This meeting has already stopped."
NOT_READY = "The parts are not all heard yet, or the notes are being written."
NOT_IN_TEAM_SCOPE = "The meeting is not shared with a team."
NOT_CORRECTABLE = "The notes can be corrected once they are written."
NOT_THESE_TASKS = "Correct each task of the notes once, and no other."
TASK_TEXT_EMPTY = "A task needs some text."


class NewMeeting(BaseModel):
    title: Title


class Created(BaseModel):
    id: UUID


class Summary(BaseModel):
    id: UUID
    title: str
    mine: bool
    team_id: UUID | None
    started_at: datetime
    seconds: int
    state: str
    notes_state: str


class Listing(BaseModel):
    meetings: list[Summary]
    # What must be set before a meeting can be recorded. Empty when all is set.
    missing: list[str]


class PartShown(BaseModel):
    number: int
    state: str
    text: str
    problem: str | None
    # The day the audio is deleted. None once it is gone.
    audio_until: datetime | None


class TaskShown(BaseModel):
    id: UUID
    text: str
    who: Who | None
    when: When | None
    made: bool
    card_id: UUID | None


class Shown(BaseModel):
    id: UUID
    title: str
    mine: bool
    team_id: UUID | None
    started_at: datetime
    seconds: int
    state: str
    notes_state: str
    problem: str | None
    summary: str
    decisions: list[str]
    tasks: list[TaskShown]
    parts: list[PartShown]
    missing: list[str]


class Share(BaseModel):
    team_id: UUID


class Stopped(BaseModel):
    seconds: int = Field(ge=0, le=MAX_SECONDS)


def summary(meeting: Meeting, user_id: UUID) -> Summary:
    return Summary(
        id=meeting.id,
        title=meeting.title,
        mine=meeting.owner_id == user_id,
        team_id=meeting.team_id,
        started_at=meeting.started_at,
        seconds=meeting.seconds,
        state=meeting.state,
        notes_state=meeting.notes_state,
    )


@router.get("/meetings")
async def list_meetings(user: CurrentUser, session: Session, settings: AppSettings) -> Listing:
    in_my_team = select(TeamMember.team_id).where(TeamMember.user_id == user.id)
    rows = await session.scalars(
        select(Meeting)
        .where(or_(Meeting.owner_id == user.id, Meeting.team_id.in_(in_my_team)))
        .order_by(Meeting.started_at.desc())
        .limit(LIST_LIMIT)
    )
    return Listing(
        meetings=[summary(meeting, user.id) for meeting in rows],
        missing=missing(settings),
    )


@router.post("/meetings", status_code=201)
async def create_meeting(
    body: NewMeeting, user: CurrentUser, session: Session, settings: AppSettings
) -> Created:
    names = missing(settings)
    if names:
        raise HTTPException(409, sentence(names))
    meeting = Meeting(owner_id=user.id, title=body.title)
    session.add(meeting)
    await session.flush()
    await session.commit()
    return Created(id=meeting.id)


@router.get("/meetings/{meeting_id}")
async def show_meeting(
    meeting_id: UUID, user: CurrentUser, session: Session, settings: AppSettings
) -> Shown:
    meeting = await find(session, meeting_id, user.id)
    parts = await session.scalars(
        select(MeetingPart).where(MeetingPart.meeting_id == meeting.id).order_by(MeetingPart.number)
    )
    cards = {
        task: card
        for task, card in await session.execute(
            select(MeetingCard.task_id, MeetingCard.card_id).where(
                MeetingCard.meeting_id == meeting.id
            )
        )
    }
    notes = None if meeting.notes is None else Notes.model_validate(meeting.notes)
    tasks = [] if notes is None else notes.tasks
    return Shown(
        id=meeting.id,
        title=meeting.title,
        mine=meeting.owner_id == user.id,
        team_id=meeting.team_id,
        started_at=meeting.started_at,
        seconds=meeting.seconds,
        state=meeting.state,
        notes_state=meeting.notes_state,
        problem=meeting.problem,
        summary="" if notes is None else notes.summary,
        decisions=[] if notes is None else notes.decisions,
        tasks=[
            TaskShown(
                id=task.id,
                text=task.text,
                who=task.who,
                when=task.when,
                made=task.id in cards,
                card_id=cards.get(task.id),
            )
            for task in tasks
        ],
        missing=missing(settings),
        parts=[
            PartShown(
                number=part.number,
                state=part.state,
                text=part.text,
                problem=part.problem,
                audio_until=(
                    part.created_at + timedelta(days=settings.meeting_audio_days)
                    if part.audio_kept
                    else None
                ),
            )
            for part in parts
        ],
    )


@router.post("/meetings/{meeting_id}", status_code=204)
async def rename_meeting(
    meeting_id: UUID, body: NewMeeting, user: CurrentUser, session: Session
) -> None:
    meeting = await find(session, meeting_id, user.id, owner=True, lock=True)
    meeting.title = body.title
    await session.commit()


@router.delete("/meetings/{meeting_id}", status_code=204)
async def delete_meeting(
    meeting_id: UUID, request: Request, user: CurrentUser, session: Session
) -> None:
    meeting = await find(session, meeting_id, user.id, owner=True, lock=True)
    keys = list(
        await session.scalars(select(MeetingPart.key).where(MeetingPart.meeting_id == meeting.id))
    )
    await session.delete(meeting)
    await session.commit()
    # A key that cannot be deleted now is left to the daily clean-up, which finds it by its prefix.
    storage = getattr(request.app.state, "storage", None)
    for key in keys:
        if storage is not None:
            await try_delete(storage, key)


@router.post("/meetings/{meeting_id}/share", status_code=204)
async def share_meeting(meeting_id: UUID, body: Share, user: CurrentUser, session: Session) -> None:
    meeting = await find(session, meeting_id, user.id, owner=True, lock=True)
    await find_team(session, body.team_id, user.id, "member")
    meeting.team_id = body.team_id
    await session.commit()


@router.delete("/meetings/{meeting_id}/share", status_code=204)
async def unshare_meeting(meeting_id: UUID, user: CurrentUser, session: Session) -> None:
    meeting = await find(session, meeting_id, user.id, owner=True, lock=True)
    if meeting.team_id is None:
        raise HTTPException(409, NOT_IN_TEAM_SCOPE)
    meeting.team_id = None
    await session.commit()


@router.post("/meetings/{meeting_id}/stop", status_code=204)
async def stop_meeting(
    meeting_id: UUID, body: Stopped, request: Request, user: CurrentUser, session: Session
) -> None:
    meeting = await find(session, meeting_id, user.id, owner=True, lock=True)
    if meeting.state != "recording":
        raise HTTPException(409, ALREADY_STOPPED)
    meeting.state = "stopped"
    meeting.seconds = body.seconds
    await session.commit()
    await write_when_ready(
        session,
        meeting,
        lambda: ai_for(request, session, user, meeting.team_id),
    )
    await session.commit()


class TaskText(BaseModel):
    id: UUID
    text: str = Field(max_length=300)


class NotesIn(BaseModel):
    summary: str = Field(max_length=2000)
    decisions: list[str] = Field(max_length=30)
    tasks: list[TaskText] = Field(max_length=30)


@router.post("/meetings/{meeting_id}/notes", status_code=204)
async def correct_notes(
    meeting_id: UUID, body: NotesIn, user: CurrentUser, session: Session
) -> None:
    """The owner's correction of the notes: the summary, the decisions and the text of each task.
    Tasks cannot be added or removed here."""
    meeting = await find(session, meeting_id, user.id, owner=True, lock=True)
    if meeting.notes_state != "ready" or meeting.notes is None:
        raise HTTPException(409, NOT_CORRECTABLE)
    notes = Notes.model_validate(meeting.notes)
    texts = {item.id: clean(item.text).strip() for item in body.tasks}
    if len(texts) != len(body.tasks) or set(texts) != {task.id for task in notes.tasks}:
        raise HTTPException(422, NOT_THESE_TASKS)
    if not all(texts.values()):
        raise HTTPException(422, TASK_TEXT_EMPTY)
    corrected = Notes(
        summary=clean(body.summary).strip(),
        decisions=[clean(text).strip() for text in body.decisions if clean(text).strip()],
        tasks=[task.model_copy(update={"text": texts[task.id]}) for task in notes.tasks],
    )
    meeting.notes = corrected.model_dump(mode="json")
    await session.commit()


@router.post("/meetings/{meeting_id}/notes/write", status_code=204)
async def write_notes_again(
    meeting_id: UUID, request: Request, user: CurrentUser, session: Session
) -> None:
    meeting = await find(session, meeting_id, user.id, owner=True, lock=True)
    working = meeting.notes_state == "writing" and not stuck(meeting.notes_at)
    if meeting.state != "stopped" or working or not await parts_done(session, meeting.id):
        raise HTTPException(409, NOT_READY)
    previous = meeting.notes_state
    meeting.notes_state = "writing"
    await session.commit()
    try:
        ai = await ai_for(request, session, user, meeting.team_id)
    except HTTPException:
        meeting.notes_state = previous
        await session.commit()
        raise
    start_writing(session, meeting, ai)
    await session.commit()
