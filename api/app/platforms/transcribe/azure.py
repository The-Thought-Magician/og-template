"""Azure AI Speech, through fast transcription."""

import json
from dataclasses import dataclass
from typing import Any, ClassVar, cast

import httpx
from pydantic import Field, SecretStr

from app.platforms import Platform, PlatformError, PlatformSettings, call, read_answer
from app.platforms.transcribe import MAX_SECONDS, TIMEOUT, Audio, Transcriber

PLATFORM = Platform(
    name="Azure AI Speech",
    kind="backend",
    docs="https://learn.microsoft.com/en-us/azure/ai-services/speech-service/fast-transcription-create",
    tested="fake",
)
# Azure picks the main language of the note from these.
LOCALES = ["en-IN", "hi-IN"]


class Settings(PlatformSettings):
    azure_speech_key: SecretStr
    # It is part of the address, so only a name is taken.
    azure_speech_resource: str = Field(pattern=r"^[A-Za-z0-9-]+$")


@dataclass(frozen=True)
class AzureSpeech:
    max_seconds: ClassVar[int] = MAX_SECONDS
    http: httpx.AsyncClient
    settings: Settings

    async def transcribe(self, audio: Audio) -> str:
        request = self.http.build_request(
            "POST",
            f"https://{self.settings.azure_speech_resource}.cognitiveservices.azure.com"
            "/speechtotext/transcriptions:transcribe",
            params={"api-version": "2025-10-15"},
            data={"definition": json.dumps({"locales": LOCALES})},
            files={"audio": audio.part},
            headers={
                "Ocp-Apim-Subscription-Key": self.settings.azure_speech_key.get_secret_value()
            },
            timeout=TIMEOUT,
        )
        response = await call(PLATFORM.name, self.http, request)
        phrases = read_answer(PLATFORM.name, response, "combinedPhrases")
        try:
            return " ".join(str(phrase["text"]) for phrase in cast(list[Any], phrases)).strip()
        except (LookupError, TypeError):
            raise PlatformError(PLATFORM.name, response.status_code, "unexpected_answer") from None


def connect(http: httpx.AsyncClient) -> Transcriber:
    return AzureSpeech(http, Settings.read())
