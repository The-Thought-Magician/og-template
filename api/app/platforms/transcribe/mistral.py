"""Mistral, with its Voxtral model."""

from dataclasses import dataclass
from typing import ClassVar

import httpx
from pydantic import SecretStr

from app.platforms import Platform, PlatformSettings, call
from app.platforms.transcribe import MAX_SECONDS, TIMEOUT, Audio, Transcriber, words

PLATFORM = Platform(
    name="Mistral",
    kind="backend",
    docs="https://docs.mistral.ai/api/endpoint/audio/transcriptions",
    tested="fake",
)


class Settings(PlatformSettings):
    mistral_api_key: SecretStr


@dataclass(frozen=True)
class Mistral:
    max_seconds: ClassVar[int] = MAX_SECONDS
    http: httpx.AsyncClient
    settings: Settings

    async def transcribe(self, audio: Audio) -> str:
        key = self.settings.mistral_api_key.get_secret_value()
        request = self.http.build_request(
            "POST",
            "https://api.mistral.ai/v1/audio/transcriptions",
            data={"model": "voxtral-mini-latest"},
            files={"file": audio.part},
            headers={"Authorization": f"Bearer {key}"},
            timeout=TIMEOUT,
        )
        response = await call(PLATFORM.name, self.http, request)
        return words(PLATFORM.name, response, "text")


def connect(http: httpx.AsyncClient) -> Transcriber:
    return Mistral(http, Settings.read())
