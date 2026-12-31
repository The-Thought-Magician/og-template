"""Meeting jobs: a part is heard, the notes are written when every part is in, and old audio is
deleted. The storage, the speech to text and the writer are fakes, and the web calls go to a mock
transport, so no platform is reached."""

import json
from datetime import UTC, datetime, timedelta
from uuid import UUID, uuid4

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy import select, update
from test_ai_requests import Scripted
from test_files import FakeStorage

from app import worker
from app.cleanup import CLEAN
from app.config import Settings
from app.jobs import Services
from app.meetings import jobs as meeting_jobs
from app.models import JobOutbox, Meeting, MeetingPart, User
from app.platforms import PlatformError
from app.platforms.ai_text import Prompt, Reply
from app.platforms.storage import Info
from app.platforms.transcribe import Audio, Unusable

AUDIO = b"abcd"
FAILED_PART = "I could not turn this part into text. Try again."
WRONG_SIZE = "The audio of this part is not the size it was sent with."
NO_AI = "AI is not set up here."
NO_TEXT = "There is no text to write notes from."
UNAVAILABLE = "The AI service did not answer. Try again."
TOO_LONG = (
    "This meeting is too long for notes. Its text is more than 40 pieces of 12,000 characters."
)
DAY = "2026-12-31"


class Heard:
    """A speech to text platform: the words it gives, or the error it raises."""

    def __init__(self, words: str | BaseException) -> None:
        self.words = words
        self.heard: list[Audio] = []

    async def transcribe(self, audio: Audio) -> str:
        self.heard.append(audio)
        if isinstance(self.words, BaseException):
            raise self.words
        return self.words


class Interfering(Scripted):
    """A writer that changes the meeting while it writes, as a second request could."""

    def __init__(self, app: FastAPI, answer: str) -> None:
        super().__init__(answer)
        self.app = app

    async def answer(self, prompt: Prompt) -> Reply:
        async with self.app.state.sessions.begin() as session:
            meeting = await session.scalar(select(Meeting))
            assert meeting is not None
            meeting.notes_state = "none"
        return await super().answer(prompt)


def notes_answer(summary: str) -> str:
    return json.dumps({"summary": summary, "decisions": [], "tasks": []})


@pytest.fixture
def settings(settings: Settings) -> Settings:
    settings.meetings_enabled = True
    return settings


@pytest.fixture
def storage() -> FakeStorage:
    return FakeStorage()


def wire(
    app: FastAPI,
    monkeypatch: pytest.MonkeyPatch,
    storage: FakeStorage | None = None,
    heard: Heard | None = None,
    writer: Scripted | None = None,
) -> None:
    """Connects the fakes wherever a job asks for a platform. A writer means AI is set up."""
    # Set after the app is built: a name is connected when the app starts, and this one is fake.
    app.state.settings.ai_text_provider = None if writer is None else "fake-ai"
    fakes: dict[str, object] = {"storage": storage, "transcribe": heard, "ai_text": writer}

    def connect(feature: str, name: str, http: httpx.AsyncClient, kind: type) -> object:
        return fakes[feature]

    monkeypatch.setattr(meeting_jobs, "connect", connect)


def services_for(app: FastAPI, audio: bytes = AUDIO) -> Services:
    def serve(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, content=audio)

    http = httpx.AsyncClient(transport=httpx.MockTransport(serve))
    return Services(app.state.sessions, http, app.state.settings)


async def make_meeting(app: FastAPI, state: str = "stopped") -> tuple[UUID, UUID]:
    async with app.state.sessions.begin() as session:
        person = User(email="dana@example.com")
        session.add(person)
        await session.flush()
        meeting = Meeting(owner_id=person.id, title="Weekly", state=state)
        session.add(meeting)
        await session.flush()
        return meeting.id, person.id


async def insert_part(
    app: FastAPI, meeting_id: UUID, number: int, state: str, text: str = "", size: int = 4
) -> None:
    async with app.state.sessions.begin() as session:
        session.add(
            MeetingPart(
                meeting_id=meeting_id,
                number=number,
                key=f"meetings/{meeting_id}/{number}",
                content_type="audio/webm",
                size=size,
                state=state,
                text=text,
            )
        )


async def part_row(app: FastAPI, meeting_id: UUID, number: int) -> MeetingPart:
    async with app.state.sessions() as session:
        found = await session.scalar(
            select(MeetingPart).where(
                MeetingPart.meeting_id == meeting_id, MeetingPart.number == number
            )
        )
    assert found is not None
    return found


async def meeting_row(app: FastAPI, meeting_id: UUID) -> Meeting:
    async with app.state.sessions() as session:
        found = await session.get(Meeting, meeting_id)
    assert found is not None
    return found


async def queued(app: FastAPI) -> list[str]:
    async with app.state.sessions() as session:
        return list(await session.scalars(select(JobOutbox.body)))


async def hear(app: FastAPI, meeting_id: UUID, number: int, services: Services) -> None:
    await meeting_jobs.transcribe(services, {"meeting": str(meeting_id), "number": number})


async def test_a_part_that_is_not_waiting_is_left_alone(
    app: FastAPI, monkeypatch: pytest.MonkeyPatch, storage: FakeStorage
) -> None:
    wire(app, monkeypatch, storage=storage, heard=Heard("Never heard"))
    meeting_id, _ = await make_meeting(app)
    await insert_part(app, meeting_id, 1, state="done", text="Kept")
    await hear(app, meeting_id, 1, services_for(app))
    assert (await part_row(app, meeting_id, 1)).text == "Kept"
    await hear(app, meeting_id, 9, services_for(app))


async def test_a_heard_part_keeps_its_words(
    app: FastAPI, monkeypatch: pytest.MonkeyPatch, storage: FakeStorage
) -> None:
    heard = Heard("  Hello there \n")
    wire(app, monkeypatch, storage=storage, heard=heard)
    meeting_id, _ = await make_meeting(app, state="recording")
    await insert_part(app, meeting_id, 1, state="uploaded")
    storage.objects[f"meetings/{meeting_id}/1"] = Info(size=4, content_type="audio/webm")
    await hear(app, meeting_id, 1, services_for(app))
    part = await part_row(app, meeting_id, 1)
    assert part.state == "done"
    assert part.text == "Hello there"
    assert part.problem is None
    [sent] = heard.heard
    assert sent.data == AUDIO
    assert sent.media_type == "audio/webm"
    assert await queued(app) == []


async def test_control_characters_are_dropped_from_a_heard_part(
    app: FastAPI, monkeypatch: pytest.MonkeyPatch, storage: FakeStorage
) -> None:
    wire(app, monkeypatch, storage=storage, heard=Heard("Hello\x00 \x07there"))
    meeting_id, _ = await make_meeting(app, state="recording")
    await insert_part(app, meeting_id, 1, state="uploaded")
    storage.objects[f"meetings/{meeting_id}/1"] = Info(size=4, content_type="audio/webm")
    await hear(app, meeting_id, 1, services_for(app))
    assert (await part_row(app, meeting_id, 1)).text == "Hello there"


async def test_the_last_part_starts_the_notes_when_the_meeting_has_stopped(
    app: FastAPI, monkeypatch: pytest.MonkeyPatch, storage: FakeStorage
) -> None:
    wire(app, monkeypatch, storage=storage, heard=Heard("second"), writer=Scripted())
    meeting_id, _ = await make_meeting(app)
    await insert_part(app, meeting_id, 1, state="done", text="first")
    await insert_part(app, meeting_id, 2, state="uploaded")
    await hear(app, meeting_id, 2, services_for(app))
    stored = await meeting_row(app, meeting_id)
    assert stored.notes_state == "writing"
    [body] = await queued(app)
    assert '"meeting-notes"' in body


async def test_the_notes_say_why_they_cannot_be_written_without_ai(
    app: FastAPI, monkeypatch: pytest.MonkeyPatch, storage: FakeStorage
) -> None:
    app.state.settings.ai_text_provider = None
    wire(app, monkeypatch, storage=storage, heard=Heard("only"))
    meeting_id, _ = await make_meeting(app)
    await insert_part(app, meeting_id, 1, state="uploaded")
    await hear(app, meeting_id, 1, services_for(app))
    stored = await meeting_row(app, meeting_id)
    assert stored.notes_state == "failed"
    assert stored.problem == NO_AI


async def test_a_part_of_a_meeting_still_recording_waits_for_the_stop(
    app: FastAPI, monkeypatch: pytest.MonkeyPatch, storage: FakeStorage
) -> None:
    wire(app, monkeypatch, storage=storage, heard=Heard("only"), writer=Scripted())
    meeting_id, _ = await make_meeting(app, state="recording")
    await insert_part(app, meeting_id, 1, state="uploaded")
    await hear(app, meeting_id, 1, services_for(app))
    assert (await meeting_row(app, meeting_id)).notes_state == "none"
    assert await queued(app) == []


async def test_a_part_of_the_wrong_size_is_failed_and_says_so(
    app: FastAPI, monkeypatch: pytest.MonkeyPatch, storage: FakeStorage
) -> None:
    wire(app, monkeypatch, storage=storage, heard=Heard("never"))
    meeting_id, _ = await make_meeting(app, state="recording")
    await insert_part(app, meeting_id, 1, state="uploaded", size=9)
    await hear(app, meeting_id, 1, services_for(app))
    part = await part_row(app, meeting_id, 1)
    assert part.state == "failed"
    assert part.problem == WRONG_SIZE


async def test_a_speech_platform_that_fails_fails_the_part(
    app: FastAPI, monkeypatch: pytest.MonkeyPatch, storage: FakeStorage
) -> None:
    wire(app, monkeypatch, storage=storage, heard=Heard(RuntimeError("platform down")))
    meeting_id, _ = await make_meeting(app, state="recording")
    await insert_part(app, meeting_id, 1, state="uploaded")
    await hear(app, meeting_id, 1, services_for(app))
    part = await part_row(app, meeting_id, 1)
    assert part.state == "failed"
    assert part.problem == FAILED_PART


async def test_audio_the_platform_cannot_read_gives_its_own_sentence(
    app: FastAPI, monkeypatch: pytest.MonkeyPatch, storage: FakeStorage
) -> None:
    wire(app, monkeypatch, storage=storage, heard=Heard(Unusable("That is too long.")))
    meeting_id, _ = await make_meeting(app, state="recording")
    await insert_part(app, meeting_id, 1, state="uploaded")
    await hear(app, meeting_id, 1, services_for(app))
    part = await part_row(app, meeting_id, 1)
    assert part.state == "failed"
    assert part.problem == "That is too long."


async def test_a_download_that_fails_fails_the_part(
    app: FastAPI, monkeypatch: pytest.MonkeyPatch, storage: FakeStorage
) -> None:
    wire(app, monkeypatch, storage=storage, heard=Heard("never"))
    storage.failing = True
    meeting_id, _ = await make_meeting(app, state="recording")
    await insert_part(app, meeting_id, 1, state="uploaded")
    await hear(app, meeting_id, 1, services_for(app))
    part = await part_row(app, meeting_id, 1)
    assert part.state == "failed"
    assert part.problem == FAILED_PART


async def test_a_part_that_changed_while_it_was_heard_keeps_its_new_state(
    app: FastAPI, monkeypatch: pytest.MonkeyPatch, storage: FakeStorage
) -> None:
    meeting_id, _ = await make_meeting(app, state="recording")
    await insert_part(app, meeting_id, 1, state="uploaded")

    async def hear_and_give_up(
        services: Services, audio_key: str, content_type: str, size: int
    ) -> str:
        async with app.state.sessions.begin() as session:
            part = await session.scalar(select(MeetingPart))
            assert part is not None
            part.state = "failed"
            part.problem = "Changed by another request."
        return "Late words"

    monkeypatch.setattr(meeting_jobs, "_hear", hear_and_give_up)
    await hear(app, meeting_id, 1, services_for(app))
    part = await part_row(app, meeting_id, 1)
    assert part.state == "failed"
    assert part.text == ""


async def test_notes_are_written_from_the_parts_in_order(
    app: FastAPI, monkeypatch: pytest.MonkeyPatch
) -> None:
    writer = Scripted(notes_answer("The whole talk."))
    wire(app, monkeypatch, writer=writer)
    meeting_id, owner = await make_meeting(app)
    await insert_part(app, meeting_id, 2, state="done", text="second part")
    await insert_part(app, meeting_id, 1, state="done", text="first part")
    async with app.state.sessions.begin() as session:
        row = await session.get(Meeting, meeting_id)
        assert row is not None
        row.notes_state = "writing"
    await write_job(app, meeting_id, owner)
    stored = await meeting_row(app, meeting_id)
    assert stored.notes_state == "ready"
    assert stored.problem is None
    assert stored.notes is not None
    assert stored.notes["summary"] == "The whole talk."
    [prompt] = writer.prompts
    assert prompt.messages[0].content.index("first part") < prompt.messages[0].content.index(
        "second part"
    )


async def write_job(app: FastAPI, meeting_id: UUID, owner: UUID, team: str | None = None) -> None:
    services = services_for(app)
    await meeting_jobs.write(
        services,
        {
            "meeting": str(meeting_id),
            "user": str(owner),
            "team": team,
            "day": DAY,
        },
    )


async def test_notes_are_not_written_for_a_meeting_that_is_not_writing(
    app: FastAPI, monkeypatch: pytest.MonkeyPatch
) -> None:
    writer = Scripted()
    wire(app, monkeypatch, writer=writer)
    meeting_id, owner = await make_meeting(app)
    await write_job(app, meeting_id, owner)
    assert writer.prompts == []
    await write_job(app, uuid4(), owner)
    assert (await meeting_row(app, meeting_id)).notes_state == "none"


@pytest.mark.parametrize(
    ("ai", "problem"),
    [
        ("empty", NO_TEXT),
        ("no_ai", NO_AI),
    ],
)
async def test_notes_that_cannot_be_written_say_why(
    app: FastAPI, monkeypatch: pytest.MonkeyPatch, ai: str, problem: str
) -> None:
    writer = Scripted()
    wire(app, monkeypatch, writer=None if ai == "no_ai" else writer)
    meeting_id, owner = await make_meeting(app)
    if ai == "no_ai":
        await insert_part(app, meeting_id, 1, state="done", text="words")
    async with app.state.sessions.begin() as session:
        row = await session.get(Meeting, meeting_id)
        assert row is not None
        row.notes_state = "writing"
    await write_job(app, meeting_id, owner)
    stored = await meeting_row(app, meeting_id)
    assert stored.notes_state == "failed"
    assert stored.problem == problem
    assert writer.prompts == []


async def test_a_platform_that_fails_gives_the_request_back_and_says_so(
    app: FastAPI, monkeypatch: pytest.MonkeyPatch
) -> None:
    writer = Scripted(PlatformError("ai", 500))
    wire(app, monkeypatch, writer=writer)
    meeting_id, owner = await make_meeting(app)
    await insert_part(app, meeting_id, 1, state="done", text="words")
    async with app.state.sessions.begin() as session:
        row = await session.get(Meeting, meeting_id)
        assert row is not None
        row.notes_state = "writing"
    await write_job(app, meeting_id, owner)
    stored = await meeting_row(app, meeting_id)
    assert stored.notes_state == "failed"
    assert stored.problem == UNAVAILABLE


async def test_an_unexpected_error_in_the_writer_is_said_and_not_shown(
    app: FastAPI, monkeypatch: pytest.MonkeyPatch
) -> None:
    writer = Scripted(RuntimeError("secret detail"))
    wire(app, monkeypatch, writer=writer)
    meeting_id, owner = await make_meeting(app)
    await insert_part(app, meeting_id, 1, state="done", text="words")
    async with app.state.sessions.begin() as session:
        row = await session.get(Meeting, meeting_id)
        assert row is not None
        row.notes_state = "writing"
    await write_job(app, meeting_id, owner)
    stored = await meeting_row(app, meeting_id)
    assert stored.notes_state == "failed"
    assert stored.problem == "The notes could not be written. Try again."


async def test_a_meeting_too_long_for_notes_is_said(
    app: FastAPI, monkeypatch: pytest.MonkeyPatch
) -> None:
    writer = Scripted()
    wire(app, monkeypatch, writer=writer)
    meeting_id, owner = await make_meeting(app)
    await insert_part(app, meeting_id, 1, state="done", text="a" * (12_000 * 41))
    async with app.state.sessions.begin() as session:
        row = await session.get(Meeting, meeting_id)
        assert row is not None
        row.notes_state = "writing"
    await write_job(app, meeting_id, owner)
    stored = await meeting_row(app, meeting_id)
    assert stored.problem == TOO_LONG
    assert writer.prompts == []


async def test_notes_that_change_state_while_written_are_not_stored(
    app: FastAPI, monkeypatch: pytest.MonkeyPatch
) -> None:
    writer = Interfering(app, notes_answer("Too late."))
    wire(app, monkeypatch, writer=writer)
    meeting_id, owner = await make_meeting(app)
    await insert_part(app, meeting_id, 1, state="done", text="words")
    async with app.state.sessions.begin() as session:
        row = await session.get(Meeting, meeting_id)
        assert row is not None
        row.notes_state = "writing"
    await write_job(app, meeting_id, owner)
    stored = await meeting_row(app, meeting_id)
    assert stored.notes is None
    assert stored.notes_state == "none"


async def test_sweeping_deletes_expired_audio_and_audio_of_removed_meetings(
    app: FastAPI,
) -> None:
    storage = FakeStorage()
    meeting_id, _ = await make_meeting(app)
    await insert_part(app, meeting_id, 1, state="done")
    await insert_part(app, meeting_id, 2, state="done")
    async with app.state.sessions.begin() as session:
        await session.execute(
            update(MeetingPart)
            .where(MeetingPart.number == 1)
            .values(created_at=datetime.now(UTC) - timedelta(days=31))
        )
    for number in (1, 2):
        storage.objects[f"meetings/{meeting_id}/{number}"] = Info(4, "audio/webm")
    storage.objects[f"meetings/{uuid4()}/1"] = Info(4, "audio/webm")
    storage.objects["other/keep.txt"] = Info(4, "text/plain")

    failed = await meeting_jobs.sweep(app.state.sessions, storage, 30)
    assert failed == 0
    assert set(storage.objects) == {f"meetings/{meeting_id}/2", "other/keep.txt"}
    old = await part_row(app, meeting_id, 1)
    assert old.audio_kept is False
    assert (await part_row(app, meeting_id, 2)).audio_kept is True


async def test_sweeping_counts_what_could_not_be_deleted(app: FastAPI) -> None:
    storage = FakeStorage()
    meeting_id, _ = await make_meeting(app)
    await insert_part(app, meeting_id, 1, state="done")
    async with app.state.sessions.begin() as session:
        await session.execute(
            update(MeetingPart).values(created_at=datetime.now(UTC) - timedelta(days=31))
        )
    storage.objects[f"meetings/{meeting_id}/1"] = Info(4, "audio/webm")
    storage.objects[f"meetings/{uuid4()}/1"] = Info(4, "audio/webm")
    storage.failing = True
    failed = await meeting_jobs.sweep(app.state.sessions, storage, 30)
    # The old audio, which is kept, and the object of a removed meeting.
    assert failed == 2
    assert (await part_row(app, meeting_id, 1)).audio_kept is True


async def test_the_clean_up_job_fails_for_the_worker_to_retry(
    app: FastAPI, monkeypatch: pytest.MonkeyPatch
) -> None:
    storage = FakeStorage()
    storage.objects["meetings/left/1"] = Info(4, "audio/webm")
    storage.failing = True
    wire(app, monkeypatch, storage=storage)
    with pytest.raises(RuntimeError):
        await meeting_jobs.clean_audio(services_for(app), {})
    storage.failing = False
    await meeting_jobs.clean_audio(services_for(app), {})
    assert storage.objects == {}


async def test_the_worker_schedules_the_daily_clean_up_only_with_storage_and_meetings(
    app: FastAPI, monkeypatch: pytest.MonkeyPatch
) -> None:
    puts: list[tuple[str, str]] = []

    class Scheduler:
        async def put(self, name: str, cron: str, zone: str, message: str) -> None:
            puts.append((name, cron))

    monkeypatch.setattr(worker, "connect", lambda *args: Scheduler())
    services = services_for(app)
    settings = app.state.settings
    settings.schedule_provider = "fake"
    await worker.schedule(services)
    assert puts == []
    settings.storage_provider = "fake"
    await worker.schedule(services)
    assert puts == [(CLEAN, "17 * * * *"), (meeting_jobs.CLEAN_AUDIO, "23 3 * * *")]
