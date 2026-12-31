"""Meetings: who sees and changes one, the setup that must be there first, sharing with a team, and
stopping. The AI is a script of answers, so no model is called. Other meeting tests import the
helpers below."""

from datetime import UTC, datetime, timedelta
from uuid import UUID

import pytest
from fastapi import FastAPI
from httpx import AsyncClient
from sqlalchemy import select
from test_ai_requests import Scripted
from test_files import FakeStorage
from test_teams import Join, add, make_team, user_id

from app.config import Settings
from app.meetings.notes import Notes
from app.models import JobOutbox, Meeting, MeetingPart
from app.platforms.storage import Info

NOT_FOUND = "That meeting does not exist."
OWNER_ONLY = "Only the owner of this meeting can do that."
SETUP = "Meetings need these settings first: STORAGE_PROVIDER, QUEUE_PROVIDER, TRANSCRIBE_PROVIDER."
ALREADY_STOPPED = "This meeting has already stopped."
NOT_READY = "The parts are not all heard yet, or the notes are being written."
NOT_IN_TEAM = "The meeting is not shared with a team."
OWNER_AI = "AI is set up for its owner only here."
NOT_SET = "AI is not set up here."
NOT_CORRECTABLE = "The notes can be corrected once they are written."
NOT_THESE_TASKS = "Correct each task of the notes once, and no other."
TASK_TEXT_EMPTY = "A task needs some text."
TASK = "00000000-0000-4000-8000-000000000001"


@pytest.fixture
def settings(settings: Settings) -> Settings:
    settings.meetings_enabled = True
    return settings


def equip(app: FastAPI) -> FakeStorage:
    """Storage, a queue and speech to text, as a real server has them. The routes check the
    settings only, so a name is enough for the platforms, which the tests never connect."""
    settings = app.state.settings
    settings.storage_provider = "fake"
    settings.queue_provider = "fake"
    settings.transcribe_provider = "fake"
    app.state.storage = FakeStorage()
    return app.state.storage


async def meeting_of(app: FastAPI, meeting_id: str) -> Meeting:
    async with app.state.sessions() as session:
        found = await session.get(Meeting, UUID(meeting_id))
    assert found is not None
    return found


async def part_of(app: FastAPI, meeting_id: str, number: int) -> MeetingPart:
    async with app.state.sessions() as session:
        found = await session.scalar(
            select(MeetingPart).where(
                MeetingPart.meeting_id == UUID(meeting_id), MeetingPart.number == number
            )
        )
    assert found is not None
    return found


async def add_part(
    app: FastAPI, meeting_id: str, number: int, state: str = "done", text: str = "Hello"
) -> None:
    async with app.state.sessions.begin() as session:
        session.add(
            MeetingPart(
                meeting_id=UUID(meeting_id),
                number=number,
                key=f"meetings/{meeting_id}/{number}",
                content_type="audio/webm",
                size=10,
                state=state,
                text=text,
            )
        )


async def queued(app: FastAPI) -> list[str]:
    async with app.state.sessions() as session:
        return list(await session.scalars(select(JobOutbox.body)))


async def start_meeting(client: AsyncClient, title: str = "Weekly") -> str:
    response = await client.post("/api/meetings", json={"title": title})
    assert response.status_code == 201, response.text
    return response.json()["id"]


async def share_with(client: AsyncClient, meeting_id: str, team: str) -> None:
    response = await client.post(f"/api/meetings/{meeting_id}/share", json={"team_id": team})
    assert response.status_code == 204, response.text


def script_notes(app: FastAPI, *answers: str | BaseException) -> Scripted:
    """Puts a writer in place of the platform, answering from the script."""
    writer = Scripted(*answers)
    app.state.writer = writer
    return writer


@pytest.fixture
async def owner(join: Join) -> AsyncClient:
    return await join("dana")


async def test_meetings_are_refused_until_storage_queue_and_speech_are_set(
    app: FastAPI, owner: AsyncClient
) -> None:
    response = await owner.post("/api/meetings", json={"title": "Weekly"})
    assert response.status_code == 409
    assert response.json()["detail"] == SETUP
    listing = (await owner.get("/api/meetings")).json()
    assert listing == {
        "meetings": [],
        "missing": [
            "STORAGE_PROVIDER",
            "QUEUE_PROVIDER",
            "TRANSCRIBE_PROVIDER",
        ],
    }


async def test_a_meeting_is_made_private_and_listed_for_its_owner(
    app: FastAPI, owner: AsyncClient
) -> None:
    equip(app)
    meeting = await start_meeting(owner, "  Weekly sync  ")
    listing = (await owner.get("/api/meetings")).json()
    assert listing["missing"] == []
    [row] = listing["meetings"]
    assert row["id"] == meeting
    assert row["title"] == "Weekly sync"
    assert row["mine"] is True
    assert row["team_id"] is None
    assert row["state"] == "recording"
    assert row["notes_state"] == "none"


async def test_a_blank_title_is_refused(app: FastAPI, owner: AsyncClient) -> None:
    equip(app)
    response = await owner.post("/api/meetings", json={"title": "   "})
    assert response.status_code == 422


async def test_an_outsider_and_an_unknown_id_get_the_same_404(
    app: FastAPI, owner: AsyncClient, join: Join
) -> None:
    equip(app)
    meeting = await start_meeting(owner)
    stranger = await join("sam")
    outsider = await stranger.get(f"/api/meetings/{meeting}")
    unknown = await stranger.get("/api/meetings/00000000-0000-4000-8000-000000000000")
    assert outsider.status_code == unknown.status_code == 404
    assert outsider.json() == unknown.json() == {"detail": NOT_FOUND}


async def test_a_private_meeting_is_not_seen_by_a_team_member(
    app: FastAPI, owner: AsyncClient, join: Join
) -> None:
    equip(app)
    meeting = await start_meeting(owner)
    team = await make_team(owner)
    member = await join("mia")
    await add(app, team, "mia", "member")
    assert (await member.get(f"/api/meetings/{meeting}")).status_code == 404


async def test_a_shared_meeting_is_read_by_its_team_and_changed_only_by_its_owner(
    app: FastAPI, owner: AsyncClient, join: Join
) -> None:
    equip(app)
    meeting = await start_meeting(owner, "Plan")
    team = await make_team(owner)
    await share_with(owner, meeting, team)
    member = await join("mia")
    await add(app, team, "mia", "member")

    seen = await member.get(f"/api/meetings/{meeting}")
    assert seen.status_code == 200
    assert seen.json()["mine"] is False
    assert seen.json()["team_id"] == team
    assert [row["id"] for row in (await member.get("/api/meetings")).json()["meetings"]] == [
        meeting
    ]

    renamed = await member.post(f"/api/meetings/{meeting}", json={"title": "Mine now"})
    assert renamed.status_code == 403
    assert renamed.json()["detail"] == OWNER_ONLY
    deleted = await member.delete(f"/api/meetings/{meeting}")
    assert deleted.status_code == 403
    assert (await member.delete(f"/api/meetings/{meeting}/share")).status_code == 403


async def test_the_owner_renames_a_meeting(app: FastAPI, owner: AsyncClient) -> None:
    equip(app)
    meeting = await start_meeting(owner)
    response = await owner.post(f"/api/meetings/{meeting}", json={"title": "Renamed"})
    assert response.status_code == 204
    assert (await meeting_of(app, meeting)).title == "Renamed"


async def test_sharing_needs_membership_of_the_team(
    app: FastAPI, owner: AsyncClient, join: Join
) -> None:
    equip(app)
    meeting = await start_meeting(owner)
    team = await make_team(owner)
    ola = await join("ola")
    their_team = await make_team(ola, "Their team")
    refused = await owner.post(f"/api/meetings/{meeting}/share", json={"team_id": their_team})
    assert refused.status_code == 404
    assert (await meeting_of(app, meeting)).team_id is None
    accepted = await owner.post(f"/api/meetings/{meeting}/share", json={"team_id": team})
    assert accepted.status_code == 204
    assert (await meeting_of(app, meeting)).team_id == UUID(team)


async def test_unsharing_makes_the_meeting_private_again(app: FastAPI, owner: AsyncClient) -> None:
    equip(app)
    meeting = await start_meeting(owner)
    assert (await owner.delete(f"/api/meetings/{meeting}/share")).json()["detail"] == NOT_IN_TEAM
    team = await make_team(owner)
    await share_with(owner, meeting, team)
    assert (await owner.delete(f"/api/meetings/{meeting}/share")).status_code == 204
    assert (await meeting_of(app, meeting)).team_id is None


async def test_deleting_a_meeting_removes_its_audio_objects(
    app: FastAPI, owner: AsyncClient
) -> None:
    storage = equip(app)
    meeting = await start_meeting(owner)
    await add_part(app, meeting, 1)
    storage.objects[f"meetings/{meeting}/1"] = Info(size=10, content_type="audio/webm")
    assert (await owner.delete(f"/api/meetings/{meeting}")).status_code == 204
    assert storage.objects == {}
    assert (await owner.get(f"/api/meetings/{meeting}")).status_code == 404


async def test_deleting_keeps_going_when_the_audio_cannot_be_removed(
    app: FastAPI, owner: AsyncClient
) -> None:
    storage = equip(app)
    meeting = await start_meeting(owner)
    await add_part(app, meeting, 1)
    storage.objects[f"meetings/{meeting}/1"] = Info(size=10, content_type="audio/webm")
    storage.failing = True
    assert (await owner.delete(f"/api/meetings/{meeting}")).status_code == 204
    assert (await owner.get(f"/api/meetings/{meeting}")).status_code == 404


async def test_deleting_without_storage_has_no_audio_to_remove(
    app: FastAPI, owner: AsyncClient
) -> None:
    meeting = await start_meeting_without_setup(app, owner)
    assert (await owner.delete(f"/api/meetings/{meeting}")).status_code == 204


async def test_deleting_without_storage_leaves_the_audio_to_the_clean_up(
    app: FastAPI, owner: AsyncClient
) -> None:
    """Storage was turned off after the audio was kept: the meeting goes, and its audio key is
    left for the daily clean-up."""
    meeting = await start_meeting_without_setup(app, owner)
    await add_part(app, meeting, 1)
    assert (await owner.delete(f"/api/meetings/{meeting}")).status_code == 204
    assert (await owner.get(f"/api/meetings/{meeting}")).status_code == 404


async def start_meeting_without_setup(app: FastAPI, owner: AsyncClient) -> str:
    """A meeting row made directly, for a server that has no storage now."""
    async with app.state.sessions.begin() as session:
        person = await user_id(app, "dana")
        made = Meeting(owner_id=person, title="Old")
        session.add(made)
        await session.flush()
        return str(made.id)


async def test_the_meeting_shows_its_parts_and_the_day_their_audio_goes(
    app: FastAPI, owner: AsyncClient
) -> None:
    equip(app)
    meeting = await start_meeting(owner)
    await add_part(app, meeting, 1, text="First words")
    shown = (await owner.get(f"/api/meetings/{meeting}")).json()
    [part] = shown["parts"]
    assert part["number"] == 1
    assert part["state"] == "done"
    assert part["text"] == "First words"
    assert part["audio_until"] is not None
    assert shown["summary"] == ""
    assert shown["decisions"] == []
    assert shown["tasks"] == []


async def test_stopping_records_the_length_once(app: FastAPI, owner: AsyncClient) -> None:
    equip(app)
    meeting = await start_meeting(owner)
    response = await owner.post(f"/api/meetings/{meeting}/stop", json={"seconds": 1200})
    assert response.status_code == 204
    stopped = await meeting_of(app, meeting)
    assert stopped.state == "stopped"
    assert stopped.seconds == 1200
    again = await owner.post(f"/api/meetings/{meeting}/stop", json={"seconds": 5})
    assert again.status_code == 409
    assert again.json()["detail"] == ALREADY_STOPPED


async def test_a_negative_length_is_refused(app: FastAPI, owner: AsyncClient) -> None:
    equip(app)
    meeting = await start_meeting(owner)
    response = await owner.post(f"/api/meetings/{meeting}/stop", json={"seconds": -1})
    assert response.status_code == 422


async def test_stopping_with_no_parts_writes_nothing(app: FastAPI, owner: AsyncClient) -> None:
    equip(app)
    meeting = await start_meeting(owner)
    await owner.post(f"/api/meetings/{meeting}/stop", json={"seconds": 0})
    assert (await meeting_of(app, meeting)).notes_state == "none"
    assert await queued(app) == []


async def test_stopping_after_every_part_is_heard_says_why_the_notes_are_not_written(
    app: FastAPI, owner: AsyncClient
) -> None:
    equip(app)
    meeting = await start_meeting(owner)
    await add_part(app, meeting, 1)
    await owner.post(f"/api/meetings/{meeting}/stop", json={"seconds": 240})
    stored = await meeting_of(app, meeting)
    assert stored.notes_state == "failed"
    assert stored.problem == NOT_SET


async def test_the_owner_is_checked_before_the_notes_are_written(
    app: FastAPI, owner: AsyncClient
) -> None:
    equip(app)
    app.state.settings.ai_text_provider = "claude_cli"
    app.state.settings.claude_cli_owner_email = "someone@example.com"
    script_notes(app)
    meeting = await start_meeting(owner)
    await add_part(app, meeting, 1)
    await owner.post(f"/api/meetings/{meeting}/stop", json={"seconds": 240})
    stored = await meeting_of(app, meeting)
    assert stored.notes_state == "failed"
    assert stored.problem == OWNER_AI


async def test_stopping_with_every_part_heard_queues_the_notes(
    app: FastAPI, owner: AsyncClient
) -> None:
    equip(app)
    app.state.settings.ai_text_provider = "claude_cli"
    app.state.settings.claude_cli_owner_email = "dana@example.com"
    script_notes(app)
    meeting = await start_meeting(owner)
    await add_part(app, meeting, 1)
    await owner.post(f"/api/meetings/{meeting}/stop", json={"seconds": 240})
    stored = await meeting_of(app, meeting)
    assert stored.notes_state == "writing"
    [body] = await queued(app)
    assert '"meeting-notes"' in body


async def test_writing_the_notes_again_needs_a_stopped_meeting_with_every_part_heard(
    app: FastAPI, owner: AsyncClient
) -> None:
    equip(app)
    meeting = await start_meeting(owner)
    response = await owner.post(f"/api/meetings/{meeting}/notes/write")
    assert response.status_code == 409
    assert response.json()["detail"] == NOT_READY
    await owner.post(f"/api/meetings/{meeting}/stop", json={"seconds": 1})
    still = await owner.post(f"/api/meetings/{meeting}/notes/write")
    assert still.status_code == 409


async def test_writing_again_without_ai_gives_the_state_back(
    app: FastAPI, owner: AsyncClient
) -> None:
    equip(app)
    meeting = await start_meeting(owner)
    await add_part(app, meeting, 1)
    await owner.post(f"/api/meetings/{meeting}/stop", json={"seconds": 240})
    response = await owner.post(f"/api/meetings/{meeting}/notes/write")
    assert response.status_code == 404
    assert response.json()["detail"] == NOT_SET
    stored = await meeting_of(app, meeting)
    assert stored.notes_state == "failed"


async def test_a_viewer_cannot_stop_or_write_notes(
    app: FastAPI, owner: AsyncClient, join: Join
) -> None:
    equip(app)
    meeting = await start_meeting(owner)
    team = await make_team(owner)
    await share_with(owner, meeting, team)
    member = await join("mia")
    await add(app, team, "mia", "member")
    assert (
        await member.post(f"/api/meetings/{meeting}/stop", json={"seconds": 1})
    ).status_code == 403
    assert (await member.post(f"/api/meetings/{meeting}/notes/write")).status_code == 403


async def test_the_notes_are_shown_with_their_tasks_and_matches(
    app: FastAPI, owner: AsyncClient
) -> None:
    equip(app)
    meeting = await start_meeting(owner)
    notes = Notes.model_validate(
        {
            "summary": "Plan the launch.",
            "decisions": ["Launch on Monday"],
            "tasks": [
                {
                    "id": "00000000-0000-4000-8000-000000000001",
                    "text": "Book the room",
                    "who": {"text": "Dana", "user": None},
                    "when": {"text": "Friday", "day": None},
                }
            ],
        }
    )
    async with app.state.sessions.begin() as session:
        row = await session.get(Meeting, UUID(meeting))
        assert row is not None
        row.notes = notes.model_dump(mode="json")
        row.notes_state = "ready"
    shown = (await owner.get(f"/api/meetings/{meeting}")).json()
    assert shown["summary"] == "Plan the launch."
    assert shown["decisions"] == ["Launch on Monday"]
    [task] = shown["tasks"]
    assert task["text"] == "Book the room"
    assert task["made"] is False
    assert task["card_id"] is None
    assert task["when"] == {"text": "Friday", "day": None}


async def test_a_viewer_of_the_team_cannot_share_the_meeting(
    app: FastAPI, owner: AsyncClient, join: Join
) -> None:
    equip(app)
    meeting = await start_meeting(owner)
    team = await make_team(owner)
    await share_with(owner, meeting, team)
    viewer = await join("vic")
    await add(app, team, "vic", "viewer")
    other = await make_team(owner, "Other")
    response = await viewer.post(f"/api/meetings/{meeting}/share", json={"team_id": other})
    assert response.status_code == 403
    assert response.json()["detail"] == OWNER_ONLY
    assert (await meeting_of(app, meeting)).team_id == UUID(team)


async def test_writing_again_is_refused_while_the_notes_are_being_written(
    app: FastAPI, owner: AsyncClient
) -> None:
    equip(app)
    app.state.settings.ai_text_provider = "claude_cli"
    app.state.settings.claude_cli_owner_email = "dana@example.com"
    script_notes(app)
    meeting = await start_meeting(owner)
    await add_part(app, meeting, 1)
    await owner.post(f"/api/meetings/{meeting}/stop", json={"seconds": 240})
    assert (await meeting_of(app, meeting)).notes_state == "writing"
    again = await owner.post(f"/api/meetings/{meeting}/notes/write")
    assert again.status_code == 409
    assert again.json()["detail"] == NOT_READY
    assert len(await queued(app)) == 1


async def test_a_meeting_made_without_setup_can_be_deleted(
    app: FastAPI, owner: AsyncClient
) -> None:
    meeting = await start_meeting_without_setup(app, owner)
    assert (await owner.delete(f"/api/meetings/{meeting}")).status_code == 204
    assert (await owner.get(f"/api/meetings/{meeting}")).status_code == 404


def sample_notes() -> dict[str, object]:
    notes = {
        "summary": "Plan the launch.",
        "decisions": ["Launch on Monday"],
        "tasks": [
            {
                "id": TASK,
                "text": "Book the room",
                "who": {"text": "Dana", "user": None},
                "when": {"text": "Friday", "day": None},
            }
        ],
    }
    return Notes.model_validate(notes).model_dump(mode="json")


async def ready_notes(app: FastAPI, meeting: str) -> None:
    async with app.state.sessions.begin() as session:
        row = await session.get(Meeting, UUID(meeting))
        assert row is not None
        row.notes = sample_notes()
        row.notes_state = "ready"


async def age_notes(app: FastAPI, meeting: str, minutes: int) -> None:
    """Moves the time the notes state last changed back, as if it had waited that long."""
    async with app.state.sessions.begin() as session:
        row = await session.get(Meeting, UUID(meeting))
        assert row is not None
        row.notes_at = datetime.now(UTC) - timedelta(minutes=minutes)


async def test_notes_left_writing_for_fifteen_minutes_are_written_again(
    app: FastAPI, owner: AsyncClient
) -> None:
    equip(app)
    meeting = await start_meeting(owner)
    await add_part(app, meeting, 1)
    await owner.post(f"/api/meetings/{meeting}/stop", json={"seconds": 240})
    app.state.writer = Scripted()
    async with app.state.sessions.begin() as session:
        row = await session.get(Meeting, UUID(meeting))
        assert row is not None
        row.notes_state = "writing"
        row.notes_at = datetime.now(UTC)
    refused = await owner.post(f"/api/meetings/{meeting}/notes/write")
    assert refused.status_code == 409
    assert refused.json()["detail"] == NOT_READY
    await age_notes(app, meeting, 16)
    again = await owner.post(f"/api/meetings/{meeting}/notes/write")
    assert again.status_code == 204
    assert (await meeting_of(app, meeting)).notes_state == "writing"


async def test_the_owner_corrects_the_summary_decisions_and_task_texts(
    app: FastAPI, owner: AsyncClient
) -> None:
    equip(app)
    meeting = await start_meeting(owner)
    await ready_notes(app, meeting)
    body = {
        "summary": "Plan the big launch.",
        "decisions": ["Launch on Tuesday"],
        "tasks": [{"id": TASK, "text": "Book the large room"}],
    }
    corrected = await owner.post(f"/api/meetings/{meeting}/notes", json=body)
    assert corrected.status_code == 204
    shown = (await owner.get(f"/api/meetings/{meeting}")).json()
    assert shown["summary"] == "Plan the big launch."
    assert shown["decisions"] == ["Launch on Tuesday"]
    [task] = shown["tasks"]
    assert task["text"] == "Book the large room"
    assert task["who"]["text"] == "Dana"


async def test_notes_are_corrected_only_once_they_are_written(
    app: FastAPI, owner: AsyncClient
) -> None:
    equip(app)
    meeting = await start_meeting(owner)
    body = {"summary": "x", "decisions": [], "tasks": []}
    refused = await owner.post(f"/api/meetings/{meeting}/notes", json=body)
    assert refused.status_code == 409
    assert refused.json()["detail"] == NOT_CORRECTABLE


async def test_a_correction_names_each_task_once_and_keeps_some_text(
    app: FastAPI, owner: AsyncClient
) -> None:
    equip(app)
    meeting = await start_meeting(owner)
    await ready_notes(app, meeting)
    other = "00000000-0000-4000-8000-000000000002"
    base = {"summary": "x", "decisions": []}
    missing = await owner.post(f"/api/meetings/{meeting}/notes", json={**base, "tasks": []})
    assert missing.status_code == 422
    assert missing.json()["detail"] == NOT_THESE_TASKS
    added = await owner.post(
        f"/api/meetings/{meeting}/notes",
        json={**base, "tasks": [{"id": TASK, "text": "a"}, {"id": other, "text": "b"}]},
    )
    assert added.status_code == 422
    assert added.json()["detail"] == NOT_THESE_TASKS
    twice = await owner.post(
        f"/api/meetings/{meeting}/notes",
        json={**base, "tasks": [{"id": TASK, "text": "a"}, {"id": TASK, "text": "b"}]},
    )
    assert twice.status_code == 422
    assert twice.json()["detail"] == NOT_THESE_TASKS
    blank = await owner.post(
        f"/api/meetings/{meeting}/notes", json={**base, "tasks": [{"id": TASK, "text": " \x00 "}]}
    )
    assert blank.status_code == 422
    assert blank.json()["detail"] == TASK_TEXT_EMPTY


async def test_the_correction_drops_control_characters(app: FastAPI, owner: AsyncClient) -> None:
    equip(app)
    meeting = await start_meeting(owner)
    await ready_notes(app, meeting)
    body = {
        "summary": "Plan\x00 it\x07",
        "decisions": ["Launch\x1f", "\x00"],
        "tasks": [{"id": TASK, "text": "Book\x0b the room"}],
    }
    assert (await owner.post(f"/api/meetings/{meeting}/notes", json=body)).status_code == 204
    shown = (await owner.get(f"/api/meetings/{meeting}")).json()
    assert shown["summary"] == "Plan it"
    assert shown["decisions"] == ["Launch"]
    assert shown["tasks"][0]["text"] == "Book the room"


async def test_the_meeting_says_which_settings_are_missing(
    app: FastAPI, owner: AsyncClient
) -> None:
    meeting = await start_meeting_without_setup(app, owner)
    shown = (await owner.get(f"/api/meetings/{meeting}")).json()
    assert shown["missing"] == [
        "STORAGE_PROVIDER",
        "QUEUE_PROVIDER",
        "TRANSCRIBE_PROVIDER",
    ]
    equip(app)
    assert (await owner.get(f"/api/meetings/{meeting}")).json()["missing"] == []
