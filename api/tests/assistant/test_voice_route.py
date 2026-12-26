"""The record button's route. It only turns audio into text; the page then sends it as typed."""

from uuid import UUID

import pytest
from fastapi import FastAPI
from httpx import AsyncClient
from test_voice import Ears
from world import OWNER, sign_in

from app.platforms.transcribe import Audio, Unusable

VOICE = "/api/assistant/voice"
WEBM = {"content-type": "audio/webm;codecs=opus"}


@pytest.fixture
def signed(app: FastAPI, client: AsyncClient, owner: UUID) -> AsyncClient:
    app.state.transcriber = Ears()
    sign_in(client, OWNER)
    return client


async def test_a_recording_comes_back_as_text(app: FastAPI, signed: AsyncClient) -> None:
    response = await signed.post(VOICE, content=b"sound", headers=WEBM)
    assert (response.status_code, response.json()) == (200, {"text": "Call the bank."})
    assert app.state.transcriber.notes == [Audio(b"sound", "audio/webm")]
    assert (await signed.get("/api/assistant")).json()["voice_seconds"] == 300


async def test_off_until_a_provider_is_chosen(app: FastAPI, signed: AsyncClient) -> None:
    app.state.transcriber = None
    assert (await signed.post(VOICE, content=b"sound", headers=WEBM)).status_code == 404
    assert (await signed.get("/api/assistant")).json()["voice_seconds"] is None


@pytest.mark.parametrize(
    ("content", "kind", "status"),
    [(b"x", "text/plain", 415), (b"x" * 20_000_001, "audio/webm", 413)],
)
async def test_what_is_not_taken(
    app: FastAPI, signed: AsyncClient, content: bytes, kind: str, status: int
) -> None:
    response = await signed.post(VOICE, content=content, headers={"content-type": kind})
    assert response.status_code == status
    assert app.state.transcriber.notes == []


async def test_a_note_that_cannot_be_used_says_why(app: FastAPI, signed: AsyncClient) -> None:
    app.state.transcriber = Ears(Unusable("I could not read that voice note."))
    response = await signed.post(VOICE, content=b"x", headers=WEBM)
    assert (response.status_code, response.json()) == (
        422,
        {"detail": "I could not read that voice note."},
    )


async def test_nothing_is_heard_while_stopped_or_from_another_site(
    app: FastAPI, signed: AsyncClient
) -> None:
    other = WEBM | {"origin": "https://evil.example"}
    assert (await signed.post(VOICE, content=b"x", headers=other)).status_code == 403
    await signed.post("/api/assistant/stop", json={"stopped": True})
    assert (await signed.post(VOICE, content=b"x", headers=WEBM)).status_code == 409
    assert app.state.transcriber.notes == []
