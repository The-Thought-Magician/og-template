"""ElevenLabs, with its Scribe model."""

from dataclasses import dataclass
from typing import ClassVar

import httpx
from pydantic import SecretStr

from app.platforms import Platform, PlatformSettings, call
from app.platforms.transcribe import MAX_SECONDS, TIMEOUT, Audio, Transcriber, words

PLATFORM = Platform(
    name="ElevenLabs",
    kind="backend",
    docs="https://elevenlabs.io/docs/api-reference/speech-to-text/convert",
    tested="fake",
)


class Settings(PlatformSettings):
    elevenlabs_api_key: SecretStr


@dataclass(frozen=True)
class ElevenLabs:
    max_seconds: ClassVar[int] = MAX_SECONDS
    http: httpx.AsyncClient
    settings: Settings

    async def transcribe(self, audio: Audio) -> str:
        key = self.settings.elevenlabs_api_key.get_secret_value()
        request = self.http.build_request(
            "POST",
            "https://api.elevenlabs.io/v1/speech-to-text",
            data={"model_id": "scribe_v2", "tag_audio_events": "false"},
            files={"file": audio.part},
            headers={"xi-api-key": key},
            timeout=TIMEOUT,
        )
        response = await call(PLATFORM.name, self.http, request)
        return words(PLATFORM.name, response, "text")


def connect(http: httpx.AsyncClient) -> Transcriber:
    return ElevenLabs(http, Settings.read())
