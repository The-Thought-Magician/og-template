"""OpenAI, through its transcriptions API."""

from dataclasses import dataclass
from typing import ClassVar

import httpx
from pydantic import SecretStr

from app.platforms import Platform, PlatformSettings, call
from app.platforms.transcribe import MAX_SECONDS, TIMEOUT, Audio, Transcriber, words

PLATFORM = Platform(
    name="OpenAI",
    kind="backend",
    docs="https://developers.openai.com/api/reference/resources/audio/subresources/transcriptions/methods/create",
    tested="fake",
)


class Settings(PlatformSettings):
    openai_api_key: SecretStr


@dataclass(frozen=True)
class OpenAI:
    max_seconds: ClassVar[int] = MAX_SECONDS
    http: httpx.AsyncClient
    settings: Settings

    async def transcribe(self, audio: Audio) -> str:
        key = self.settings.openai_api_key.get_secret_value()
        request = self.http.build_request(
            "POST",
            "https://api.openai.com/v1/audio/transcriptions",
            data={"model": "gpt-transcribe"},
            files={"file": audio.part},
            headers={"Authorization": f"Bearer {key}"},
            timeout=TIMEOUT,
        )
        response = await call(PLATFORM.name, self.http, request)
        return words(PLATFORM.name, response, "text")


def connect(http: httpx.AsyncClient) -> Transcriber:
    return OpenAI(http, Settings.read())
