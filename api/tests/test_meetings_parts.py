"""The audio parts of a meeting: a part is started, its file is checked when it arrives, a failed
part is tried again, and its text can be corrected. The storage is a fake, so no bytes move."""

from datetime import UTC, datetime, timedelta
from uuid import UUID

import pytest
from fastapi import FastAPI
from httpx import AsyncClient, Response
from sqlalchemy import select
from test_files import FakeStorage
from test_meetings_routes import (
    add_part,
    equip,
    part_of,
    queued,
    start_meeting,
    start_meeting_without_setup,
)
from test_teams import Join, add, make_team

from app.config import Settings
from app.models import MeetingPart
from app.platforms.storage import Info
from app.platforms.transcribe import MAX_BYTES

SETUP_MISSING = (
    "Meetings need these settings first: STORAGE_PROVIDER, QUEUE_PROVIDER, TRANSCRIBE_PROVIDER."
)
NOT_RECORDING = "This meeting has stopped. Its parts can no longer be sent."
ALREADY_HERE = "That part is already here."
ALREADY_SENT = "That part was already sent."
NOT_HERE = "That part did not arrive in full. Upload it again."
NOT_WAITING = "This part is not waiting to be tried again."
NOT_HEARD = "Only a part that has been heard can be corrected."
NO_PART = "That part does not exist."
STORAGE_DOWN = "Storage did not answer. Try again."
OWNER_ONLY = "Only the owner of this meeting can do that."


@pytest.fixture
def settings(settings: Settings) -> Settings:
    settings.meetings_enabled = True
    return settings


@pytest.fixture
async def owner(join: Join) -> AsyncClient:
    return await join("dana")


def new_part(
    number: int = 1, size: int = 1000, content_type: str = "audio/webm"
) -> dict[str, object]:
    return {"number": number, "size": size, "content_type": content_type}


async def start_part(client: AsyncClient, meeting: str, **changes: object) -> Response:
    body = {**new_part(), **changes}
    return await client.post(f"/api/meetings/{meeting}/parts", json=body)


async def recording(app: FastAPI, owner: AsyncClient) -> tuple[FakeStorage, str]:
    storage = equip(app)
    return storage, await start_meeting(owner)


async def test_a_part_is_refused_until_storage_queue_and_speech_are_set(
    app: FastAPI, owner: AsyncClient
) -> None:
    meeting = await start_meeting_without_setup(app, owner)
    response = await start_part(owner, meeting)
    assert response.status_code == 409
    assert response.json()["detail"] == SETUP_MISSING


async def test_starting_a_part_gives_its_address_and_keeps_its_size(
    app: FastAPI, owner: AsyncClient
) -> None:
    storage, meeting = await recording(app, owner)
    response = await start_part(owner, meeting, size=5000, content_type="audio/ogg")
    assert response.status_code == 201
    body = response.json()
    assert body["url"] == f"https://storage.test/meetings/{meeting}/1?signature=secret"
    assert body["headers"] == {"Content-Type": "audio/ogg"}
    part = await part_of(app, meeting, 1)
    assert part.state == "uploading"
    assert part.size == 5000
    assert part.content_type == "audio/ogg"
    assert part.key == f"meetings/{meeting}/1"
    assert storage.objects == {}


async def test_a_part_sent_again_while_it_uploads_takes_the_new_size(
    app: FastAPI, owner: AsyncClient
) -> None:
    _, meeting = await recording(app, owner)
    await start_part(owner, meeting, size=5000)
    response = await start_part(owner, meeting, size=7000, content_type="audio/mpeg")
    assert response.status_code == 201
    part = await part_of(app, meeting, 1)
    assert part.size == 7000
    assert part.content_type == "audio/mpeg"


async def test_a_part_that_is_already_sent_cannot_be_started_again(
    app: FastAPI, owner: AsyncClient
) -> None:
    storage, meeting = await recording(app, owner)
    await start_part(owner, meeting)
    storage.objects[f"meetings/{meeting}/1"] = Info(size=1000, content_type="audio/webm")
    await owner.post(f"/api/meetings/{meeting}/parts/1/finish")
    response = await start_part(owner, meeting)
    assert response.status_code == 409
    assert response.json()["detail"] == ALREADY_HERE


async def test_parts_cannot_be_started_after_the_meeting_stops(
    app: FastAPI, owner: AsyncClient
) -> None:
    _, meeting = await recording(app, owner)
    await owner.post(f"/api/meetings/{meeting}/stop", json={"seconds": 10})
    response = await start_part(owner, meeting)
    assert response.status_code == 409
    assert response.json()["detail"] == NOT_RECORDING


@pytest.mark.parametrize(
    "changes",
    [
        {"number": 0},
        {"number": 101},
        {"size": 0},
        {"size": MAX_BYTES + 1},
        {"content_type": "image/png"},
        {"content_type": "x" * 41},
    ],
)
async def test_a_part_must_be_a_sound_file_of_a_sane_size_and_number(
    app: FastAPI, owner: AsyncClient, changes: dict[str, object]
) -> None:
    _, meeting = await recording(app, owner)
    response = await start_part(owner, meeting, **changes)
    assert response.status_code == 422


async def test_a_storage_that_does_not_answer_stops_the_start(
    app: FastAPI, owner: AsyncClient
) -> None:
    storage, meeting = await recording(app, owner)
    storage.failing = True
    response = await start_part(owner, meeting)
    assert response.status_code == 502
    assert response.json()["detail"] == STORAGE_DOWN
    assert await _parts_of(app, meeting) == []


async def _parts_of(app: FastAPI, meeting: str) -> list[MeetingPart]:
    async with app.state.sessions() as session:
        return list(
            await session.scalars(
                select(MeetingPart).where(MeetingPart.meeting_id == UUID(meeting))
            )
        )


async def test_a_viewer_of_a_shared_meeting_cannot_send_parts(
    app: FastAPI, owner: AsyncClient, join: Join
) -> None:
    _, meeting = await recording(app, owner)
    team = await make_team(owner)
    await owner.post(f"/api/meetings/{meeting}/share", json={"team_id": team})
    viewer = await join("vic")
    await add(app, team, "vic", "viewer")
    response = await start_part(viewer, meeting)
    assert response.status_code == 403
    assert response.json()["detail"] == OWNER_ONLY


async def test_an_outsider_cannot_send_parts(app: FastAPI, owner: AsyncClient, join: Join) -> None:
    _, meeting = await recording(app, owner)
    stranger = await join("sam")
    assert (await start_part(stranger, meeting)).status_code == 404


async def test_a_part_is_finished_only_when_its_file_is_there_in_full(
    app: FastAPI, owner: AsyncClient
) -> None:
    storage, meeting = await recording(app, owner)
    await start_part(owner, meeting, size=1000)
    missing = await owner.post(f"/api/meetings/{meeting}/parts/1/finish")
    assert missing.status_code == 422
    assert missing.json()["detail"] == NOT_HERE

    storage.objects[f"meetings/{meeting}/1"] = Info(size=999, content_type="audio/webm")
    short = await owner.post(f"/api/meetings/{meeting}/parts/1/finish")
    assert short.status_code == 422

    storage.objects[f"meetings/{meeting}/1"] = Info(size=1000, content_type="audio/webm")
    done = await owner.post(f"/api/meetings/{meeting}/parts/1/finish")
    assert done.status_code == 204
    assert (await part_of(app, meeting, 1)).state == "uploaded"
    assert len(await queued(app)) == 1
    assert "meeting-transcribe" in (await queued(app))[0]

    again = await owner.post(f"/api/meetings/{meeting}/parts/1/finish")
    assert again.status_code == 409
    assert again.json()["detail"] == ALREADY_SENT


async def test_finishing_an_unknown_part_is_a_404(app: FastAPI, owner: AsyncClient) -> None:
    _, meeting = await recording(app, owner)
    response = await owner.post(f"/api/meetings/{meeting}/parts/3/finish")
    assert response.status_code == 404
    assert response.json()["detail"] == NO_PART


async def test_finishing_when_storage_does_not_answer_is_a_502(
    app: FastAPI, owner: AsyncClient
) -> None:
    storage, meeting = await recording(app, owner)
    await start_part(owner, meeting)
    storage.failing = True
    response = await owner.post(f"/api/meetings/{meeting}/parts/1/finish")
    assert response.status_code == 502
    assert response.json()["detail"] == STORAGE_DOWN


async def test_a_failed_part_is_tried_again_and_only_then(app: FastAPI, owner: AsyncClient) -> None:
    equip(app)
    meeting = await start_meeting(owner)
    await add_part(app, meeting, 1, state="failed")
    response = await owner.post(f"/api/meetings/{meeting}/parts/1/retry")
    assert response.status_code == 204
    part = await part_of(app, meeting, 1)
    assert part.state == "uploaded"
    assert part.problem is None
    assert len(await queued(app)) == 1

    not_failed = await owner.post(f"/api/meetings/{meeting}/parts/1/retry")
    assert not_failed.status_code == 409
    assert not_failed.json()["detail"] == NOT_WAITING


async def test_only_a_heard_part_can_be_corrected(app: FastAPI, owner: AsyncClient) -> None:
    equip(app)
    meeting = await start_meeting(owner)
    await add_part(app, meeting, 1, state="uploaded", text="")
    refused = await owner.post(f"/api/meetings/{meeting}/parts/1/text", json={"text": "Changed"})
    assert refused.status_code == 409
    assert refused.json()["detail"] == NOT_HEARD

    await add_part(app, meeting, 2, state="done", text="Heard it")
    corrected = await owner.post(
        f"/api/meetings/{meeting}/parts/2/text", json={"text": "Heard it right"}
    )
    assert corrected.status_code == 204
    assert (await part_of(app, meeting, 2)).text == "Heard it right"


async def test_a_correction_is_checked_for_length(app: FastAPI, owner: AsyncClient) -> None:
    equip(app)
    meeting = await start_meeting(owner)
    await add_part(app, meeting, 1, state="done")
    response = await owner.post(
        f"/api/meetings/{meeting}/parts/1/text", json={"text": "x" * 20_001}
    )
    assert response.status_code == 422


async def test_a_viewer_cannot_correct_a_part(app: FastAPI, owner: AsyncClient, join: Join) -> None:
    equip(app)
    meeting = await start_meeting(owner)
    await add_part(app, meeting, 1, state="done")
    team = await make_team(owner)
    await owner.post(f"/api/meetings/{meeting}/share", json={"team_id": team})
    viewer = await join("vic")
    await add(app, team, "vic", "viewer")
    response = await viewer.post(f"/api/meetings/{meeting}/parts/1/text", json={"text": "No"})
    assert response.status_code == 403
    assert (await part_of(app, meeting, 1)).text == "Hello"


async def test_a_part_left_transcribing_for_fifteen_minutes_is_tried_again(
    app: FastAPI, owner: AsyncClient
) -> None:
    equip(app)
    meeting = await start_meeting(owner)
    await add_part(app, meeting, 1, state="transcribing", text="")
    too_soon = await owner.post(f"/api/meetings/{meeting}/parts/1/retry")
    assert too_soon.status_code == 409
    assert too_soon.json()["detail"] == NOT_WAITING
    async with app.state.sessions.begin() as session:
        row = await session.scalar(
            select(MeetingPart).where(MeetingPart.meeting_id == UUID(meeting))
        )
        assert row is not None
        row.state_at = datetime.now(UTC) - timedelta(minutes=16)
    retried = await owner.post(f"/api/meetings/{meeting}/parts/1/retry")
    assert retried.status_code == 204
    assert (await part_of(app, meeting, 1)).state == "uploaded"
    assert len(await queued(app)) == 1
