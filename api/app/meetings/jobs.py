"""Background work for meetings: hear a part, write the notes, delete old audio.

Each job reads the state it finds and does nothing when the work is already done, so a job that
runs twice changes nothing the second time. Jobs never hold a transaction while they wait for a
platform or a model.
"""

import logging
from collections.abc import Awaitable, Callable
from datetime import UTC, date, datetime, timedelta
from uuid import UUID

from fastapi import HTTPException
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.ai import Ai, take
from app.files import DOWNLOAD_LIFETIME, try_delete
from app.jobs import Services, enqueue, job
from app.meetings.notes import Notes, clean, parts_done, people_of, write_notes
from app.models import Meeting, MeetingPart, User
from app.platforms import call, connect
from app.platforms.ai_text import Writer
from app.platforms.storage import Storage
from app.platforms.transcribe import EXTENSIONS, Audio, Transcriber, Unusable

TRANSCRIBE = "meeting-transcribe"
WRITE = "meeting-notes"
CLEAN_AUDIO = "meeting-audio-clean"
# The prefix of every audio object, so that the clean-up can find the ones left behind.
AUDIO_PREFIX = "meetings/"
FAILED_PART = "I could not turn this part into text. Try again."
WRONG_SIZE = "The audio of this part is not the size it was sent with."
FAILED_NOTES = "The notes could not be written. Try again."
NO_TEXT = "There is no text to write notes from."
NO_WRITER = "AI is not set up here."

# A part or the notes left in a working state this long can be tried again.
STUCK_AFTER = timedelta(minutes=15)
log = logging.getLogger("app.meetings")


def stuck(since: datetime) -> bool:
    return datetime.now(UTC) - since >= STUCK_AFTER


def start_writing(session: AsyncSession, meeting: Meeting, ai: Ai) -> None:
    """Marks the notes as being written and queues the job. The caller commits."""
    meeting.notes_state = "writing"
    meeting.notes_at = datetime.now(UTC)
    meeting.problem = None
    enqueue(
        session,
        WRITE,
        {
            "meeting": str(meeting.id),
            "user": str(ai.user_id),
            "team": None if ai.team_id is None else str(ai.team_id),
            "day": ai.day.isoformat(),
        },
    )


async def write_when_ready(
    session: AsyncSession, meeting: Meeting, gate: Callable[[], Awaitable[Ai]]
) -> None:
    """Writes the notes once the meeting is stopped and every part is heard.

    `gate` takes one AI request for it, and a refusal is said on the meeting, not raised.
    """
    if meeting.state != "stopped" or meeting.notes_state not in ("none", "failed"):
        return
    if not await parts_done(session, meeting.id):
        return
    try:
        ai = await gate()
    except HTTPException as error:
        meeting.notes_state = "failed"
        meeting.notes_at = datetime.now(UTC)
        meeting.problem = str(error.detail)
        return
    start_writing(session, meeting, ai)


def writer_of(services: Services) -> Writer | None:
    name = services.settings.ai_text_provider
    return connect("ai_text", name, services.http, Writer) if name else None


async def _hear(services: Services, key: str, content_type: str, size: int) -> str:
    """The words of one part. Raises Unusable with a sentence, or any other error."""
    settings = services.settings
    storage = connect("storage", settings.storage_provider or "", services.http, Storage)
    name = f"part.{EXTENSIONS[content_type]}"
    address = await storage.download_address(key, name, DOWNLOAD_LIFETIME)
    response = await call("storage", services.http, services.http.build_request("GET", address))
    if len(response.content) != size:
        raise Unusable(WRONG_SIZE)
    transcriber = connect(
        "transcribe", settings.transcribe_provider or "", services.http, Transcriber
    )
    heard = await transcriber.transcribe(Audio(response.content, content_type))
    return clean(heard).strip()


async def _locked_part(
    session: AsyncSession, meeting_id: UUID, number: int
) -> tuple[MeetingPart, Meeting] | None:
    found = await session.execute(
        select(MeetingPart, Meeting)
        .join(Meeting, Meeting.id == MeetingPart.meeting_id)
        .where(MeetingPart.meeting_id == meeting_id, MeetingPart.number == number)
        .with_for_update()
    )
    return found.one_or_none()


@job(TRANSCRIBE)
async def transcribe(services: Services, data: dict[str, object]) -> None:
    meeting_id = UUID(str(data["meeting"]))
    number = int(str(data["number"]))
    async with services.sessions.begin() as session:
        found = await _locked_part(session, meeting_id, number)
        if found is None or found[0].state != "uploaded":
            return
        found[0].state = "transcribing"
        found[0].state_at = datetime.now(UTC)
        key, content_type, size = found[0].key, found[0].content_type, found[0].size
    problem: str | None = None
    text = ""
    try:
        text = await _hear(services, key, content_type, size)
    except Unusable as error:
        problem = str(error)
    except Exception as error:  # Only the type is logged: an answer or an address can hold data.
        log.warning("meeting part not heard: %s", type(error).__name__)
        problem = FAILED_PART
    # A plain session, not begin(): the AI gate below commits its request count as it goes.
    async with services.sessions() as session:
        found = await _locked_part(session, meeting_id, number)
        if found is None or found[0].state != "transcribing":
            return
        part, meeting = found
        if problem is not None:
            part.state = "failed"
            part.state_at = datetime.now(UTC)
            part.problem = problem
            await session.commit()
            return
        part.state = "done"
        part.state_at = datetime.now(UTC)
        part.text = text
        part.problem = None
        owner = await session.get(User, meeting.owner_id)
        assert owner is not None
        await write_when_ready(
            session,
            meeting,
            lambda: take(session, services.settings, writer_of(services), owner, meeting.team_id),
        )
        await session.commit()


async def _set_notes(
    services: Services, meeting_id: UUID, notes: Notes | None, problem: str | None
) -> None:
    async with services.sessions.begin() as session:
        meeting = await session.scalar(
            select(Meeting).where(Meeting.id == meeting_id).with_for_update()
        )
        if meeting is None or meeting.notes_state != "writing":
            return
        meeting.notes_at = datetime.now(UTC)
        if notes is None:
            meeting.notes_state = "failed"
            meeting.problem = problem
        else:
            meeting.notes = notes.model_dump(mode="json")
            meeting.notes_state = "ready"
            meeting.problem = None


@job(WRITE)
async def write(services: Services, data: dict[str, object]) -> None:
    meeting_id = UUID(str(data["meeting"]))
    async with services.sessions.begin() as session:
        meeting = await session.scalar(
            select(Meeting).where(Meeting.id == meeting_id).with_for_update()
        )
        if meeting is None or meeting.notes_state != "writing":
            return
        texts = await session.scalars(
            select(MeetingPart.text)
            .where(MeetingPart.meeting_id == meeting_id, MeetingPart.state == "done")
            .order_by(MeetingPart.number)
        )
        transcript = "\n".join(text for text in texts if text)
        people = await people_of(session, meeting.team_id)
    writer = writer_of(services)
    if not transcript.strip():
        await _set_notes(services, meeting_id, None, NO_TEXT)
        return
    if writer is None:
        await _set_notes(services, meeting_id, None, NO_WRITER)
        return
    team = None if data["team"] is None else UUID(str(data["team"]))
    day = date.fromisoformat(str(data["day"]))
    try:
        async with services.sessions() as ai_session:
            ai = Ai(ai_session, writer, team, UUID(str(data["user"])), day)
            notes = await write_notes(ai, transcript, people)
    except HTTPException as error:
        await _set_notes(services, meeting_id, None, str(error.detail))
    except Exception as error:  # Only the type is logged, as for the parts.
        log.warning("meeting notes not written: %s", type(error).__name__)
        await _set_notes(services, meeting_id, None, FAILED_NOTES)
    else:
        await _set_notes(services, meeting_id, notes, None)


async def sweep(sessions: async_sessionmaker[AsyncSession], storage: Storage, days: int) -> int:
    """Deletes audio past its days and audio of meetings that were deleted. Returns the failures."""
    failed = 0
    cutoff = datetime.now(UTC) - timedelta(days=days)
    async with sessions() as session:
        old = (
            await session.execute(
                select(MeetingPart.id, MeetingPart.key).where(
                    MeetingPart.audio_kept, MeetingPart.created_at < cutoff
                )
            )
        ).all()
    for part_id, key in old:
        if not await try_delete(storage, key):
            failed += 1
            continue
        async with sessions.begin() as session:
            await session.execute(
                update(MeetingPart).where(MeetingPart.id == part_id).values(audio_kept=False)
            )
    # Listed before the rows are read: an object is only there once its row is committed.
    stored = await storage.keys(AUDIO_PREFIX)
    async with sessions() as session:
        kept = set(await session.scalars(select(MeetingPart.key).where(MeetingPart.audio_kept)))
    for key in stored:
        if key not in kept and not await try_delete(storage, key):
            failed += 1
    return failed


@job(CLEAN_AUDIO)
async def clean_audio(services: Services, data: dict[str, object]) -> None:
    storage = connect("storage", services.settings.storage_provider or "", services.http, Storage)
    if await sweep(services.sessions, storage, services.settings.meeting_audio_days):
        raise RuntimeError("Some meeting audio could not be deleted.")
