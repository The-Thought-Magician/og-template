"""Groq, through its transcriptions API."""

from dataclasses import dataclass
from typing import ClassVar

import httpx
from pydantic import SecretStr

from app.platforms import Platform, PlatformSettings, call
from app.platforms.transcribe import MAX_SECONDS, TIMEOUT, Audio, Transcriber, words

PLATFORM = Platform(
    name="Groq",
    kind="backend",
    docs="https://console.groq.com/docs/speech-to-text",
    tested="fake",
)


class Settings(PlatformSettings):
    groq_api_key: SecretStr


@dataclass(frozen=True)
class Groq:
    max_seconds: ClassVar[int] = MAX_SECONDS
    http: httpx.AsyncClient
    settings: Settings

    async def transcribe(self, audio: Audio) -> str:
        key = self.settings.groq_api_key.get_secret_value()
        request = self.http.build_request(
            "POST",
            "https://api.groq.com/openai/v1/audio/transcriptions",
            data={"model": "whisper-large-v3-turbo"},
            files={"file": audio.part},
            headers={"Authorization": f"Bearer {key}"},
            timeout=TIMEOUT,
        )
        response = await call(PLATFORM.name, self.http, request)
        return words(PLATFORM.name, response, "text")


def connect(http: httpx.AsyncClient) -> Transcriber:
    return Groq(http, Settings.read())
