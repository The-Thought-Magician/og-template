"""Deepgram, with the audio as the body of its listen API."""

from dataclasses import dataclass
from typing import ClassVar

import httpx
from pydantic import SecretStr

from app.platforms import Platform, PlatformSettings, call
from app.platforms.transcribe import MAX_SECONDS, TIMEOUT, Audio, Transcriber, words

PLATFORM = Platform(
    name="Deepgram",
    kind="backend",
    docs="https://developers.deepgram.com/docs/pre-recorded-audio",
    tested="fake",
)


class Settings(PlatformSettings):
    deepgram_api_key: SecretStr


@dataclass(frozen=True)
class Deepgram:
    max_seconds: ClassVar[int] = MAX_SECONDS
    http: httpx.AsyncClient
    settings: Settings

    async def transcribe(self, audio: Audio) -> str:
        key = self.settings.deepgram_api_key.get_secret_value()
        request = self.http.build_request(
            "POST",
            "https://api.deepgram.com/v1/listen",
            params={"model": "nova-3", "language": "multi", "smart_format": "true"},
            content=audio.data,
            headers={"Authorization": f"Token {key}", "Content-Type": audio.media_type},
            timeout=TIMEOUT,
        )
        response = await call(PLATFORM.name, self.http, request)
        path = ("results", "channels", 0, "alternatives", 0, "transcript")
        return words(PLATFORM.name, response, *path)


def connect(http: httpx.AsyncClient) -> Transcriber:
    return Deepgram(http, Settings.read())
