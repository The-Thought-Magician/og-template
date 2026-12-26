"""AssemblyAI: the audio is uploaded, a transcript is asked for, then read until it is ready."""

import asyncio
from dataclasses import dataclass
from typing import ClassVar

import httpx
from pydantic import SecretStr

from app.platforms import Platform, PlatformError, PlatformSettings, call, read_answer
from app.platforms.transcribe import MAX_SECONDS, TIMEOUT, Audio, Transcriber, words

PLATFORM = Platform(
    name="AssemblyAI",
    kind="backend",
    docs="https://www.assemblyai.com/docs/pre-recorded-audio/getting-started/transcribe-an-audio-file",
    tested="fake",
)
API = "https://api.assemblyai.com/v2"
PAUSE = 1.0
POLLS = 120


class Settings(PlatformSettings):
    assemblyai_api_key: SecretStr


@dataclass(frozen=True)
class AssemblyAI:
    max_seconds: ClassVar[int] = MAX_SECONDS
    http: httpx.AsyncClient
    settings: Settings

    async def _send(
        self, method: str, path: str, *, content: bytes | None = None, json: object = None
    ) -> httpx.Response:
        request = self.http.build_request(
            method,
            f"{API}/{path}",
            content=content,
            json=json,
            headers={"authorization": self.settings.assemblyai_api_key.get_secret_value()},
            timeout=TIMEOUT,
        )
        return await call(PLATFORM.name, self.http, request)

    async def transcribe(self, audio: Audio) -> str:
        uploaded = await self._send("POST", "upload", content=audio.data)
        url = words(PLATFORM.name, uploaded, "upload_url")
        asked = await self._send(
            "POST", "transcript", json={"audio_url": url, "language_detection": True}
        )
        number = words(PLATFORM.name, asked, "id")
        for _ in range(POLLS):
            found = await self._send("GET", f"transcript/{number}")
            status = read_answer(PLATFORM.name, found, "status")
            if status == "completed":
                # A note without words has no text.
                if read_answer(PLATFORM.name, found, "text") is None:
                    return ""
                return words(PLATFORM.name, found, "text")
            if status == "error":
                raise PlatformError(PLATFORM.name, found.status_code, "failed")
            await asyncio.sleep(PAUSE)
        raise PlatformError(PLATFORM.name, code="timeout")


def connect(http: httpx.AsyncClient) -> Transcriber:
    return AssemblyAI(http, Settings.read())
