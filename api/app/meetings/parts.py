"""The audio parts of a meeting: an upload is started, finished, tried again and its text corrected.

A part is one complete audio file of up to 5 minutes. The browser sends its bytes straight to the
storage platform, so this API only checks that the file arrived with the size it was sent with.
"""

from datetime import UTC, datetime, timedelta
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, HTTPException, Request
from pydantic import AfterValidator, BaseModel, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth import CurrentUser
from app.config import AppSettings
from app.db import Session
from app.files import ask
from app.inputs import Description
from app.jobs import enqueue
from app.meetings.access import find
from app.meetings.jobs import TRANSCRIBE, stuck
from app.meetings.setup import missing, sentence
from app.models import Meeting, MeetingPart
from app.platforms.transcribe import EXTENSIONS, MAX_BYTES

router = APIRouter(prefix="/api")

PARTS_PER_MEETING = 100
UPLOAD_LIFETIME = timedelta(minutes=10)
NOT_RECORDING = "This meeting has stopped. Its parts can no longer be sent."
ALREADY_HERE = "That part is already here."
ALREADY_SENT = "That part was already sent."
NOT_HERE = "That part did not arrive in full. Upload it again."
NOT_WAITING = "This part is not waiting to be tried again."
NOT_HEARD = "Only a part that has been heard can be corrected."
NO_PART = "That part does not exist."


def known_type(value: str) -> str:
    if value not in EXTENSIONS:
        raise ValueError("Use a sound file: ogg, webm, mp4, mpeg or wav.")
    return value


class NewPart(BaseModel):
    number: int = Field(ge=1, le=PARTS_PER_MEETING)
    size: int = Field(gt=0, le=MAX_BYTES)
    content_type: Annotated[str, AfterValidator(known_type)]


class Started(BaseModel):
    url: str
    headers: dict[str, str]


class Corrected(BaseModel):
    text: Description


def key_of(meeting_id: UUID, number: int) -> str:
    return f"meetings/{meeting_id}/{number}"


async def own_part(session: AsyncSession, meeting: Meeting, number: int) -> MeetingPart:
    part = await session.scalar(
        select(MeetingPart)
        .where(MeetingPart.meeting_id == meeting.id, MeetingPart.number == number)
        .with_for_update()
    )
    if part is None:
        raise HTTPException(404, NO_PART)
    return part


@router.post("/meetings/{meeting_id}/parts", status_code=201)
async def start_part(
    meeting_id: UUID,
    body: NewPart,
    request: Request,
    user: CurrentUser,
    session: Session,
    settings: AppSettings,
) -> Started:
    names = missing(settings)
    if names:
        raise HTTPException(409, sentence(names))
    meeting = await find(session, meeting_id, user.id, owner=True, lock=True)
    if meeting.state != "recording":
        raise HTTPException(409, NOT_RECORDING)
    part = await session.scalar(
        select(MeetingPart)
        .where(MeetingPart.meeting_id == meeting.id, MeetingPart.number == body.number)
        .with_for_update()
    )
    if part is None:
        part = MeetingPart(
            meeting_id=meeting.id,
            number=body.number,
            key=key_of(meeting.id, body.number),
            content_type=body.content_type,
            size=body.size,
            state="uploading",
            state_at=datetime.now(UTC),
        )
        session.add(part)
    elif part.state != "uploading":
        raise HTTPException(409, ALREADY_HERE)
    else:
        # The same part sent again, after its address ran out: the object is put back.
        part.content_type = body.content_type
        part.size = body.size
    upload = await ask(
        request.app.state.storage.upload_address(
            part.key, part.size, part.content_type, UPLOAD_LIFETIME
        )
    )
    await session.commit()
    return Started(url=upload.url, headers=upload.headers)


@router.post("/meetings/{meeting_id}/parts/{number}/finish", status_code=204)
async def finish_part(
    meeting_id: UUID,
    number: int,
    request: Request,
    user: CurrentUser,
    session: Session,
) -> None:
    meeting = await find(session, meeting_id, user.id, owner=True, lock=True)
    part = await own_part(session, meeting, number)
    if part.state != "uploading":
        raise HTTPException(409, ALREADY_SENT)
    info = await ask(request.app.state.storage.info(part.key))
    if info is None or info.size != part.size:
        raise HTTPException(422, NOT_HERE)
    part.state = "uploaded"
    part.state_at = datetime.now(UTC)
    enqueue(session, TRANSCRIBE, {"meeting": str(meeting.id), "number": part.number})
    await session.commit()


@router.post("/meetings/{meeting_id}/parts/{number}/retry", status_code=204)
async def retry_part(meeting_id: UUID, number: int, user: CurrentUser, session: Session) -> None:
    meeting = await find(session, meeting_id, user.id, owner=True, lock=True)
    part = await own_part(session, meeting, number)
    # A part left transcribing for a while, by a job that did not finish, can be tried again too.
    if not (part.state == "failed" or (part.state == "transcribing" and stuck(part.state_at))):
        raise HTTPException(409, NOT_WAITING)
    part.state = "uploaded"
    part.state_at = datetime.now(UTC)
    part.problem = None
    enqueue(session, TRANSCRIBE, {"meeting": str(meeting.id), "number": part.number})
    await session.commit()


@router.post("/meetings/{meeting_id}/parts/{number}/text", status_code=204)
async def correct_part(
    meeting_id: UUID, number: int, body: Corrected, user: CurrentUser, session: Session
) -> None:
    meeting = await find(session, meeting_id, user.id, owner=True, lock=True)
    part = await own_part(session, meeting, number)
    if part.state != "done":
        raise HTTPException(409, NOT_HEARD)
    part.text = body.text
    await session.commit()
