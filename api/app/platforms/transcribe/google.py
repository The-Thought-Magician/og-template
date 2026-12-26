"""Google Cloud Speech-to-Text, its synchronous request.

It takes about one minute of audio. Longer audio would need a storage bucket, which this leaves out.
"""

import base64
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any, ClassVar, cast

import httpx

from app.platforms import Platform, PlatformError, call, gcp
from app.platforms.tokens import Tokens
from app.platforms.transcribe import TIMEOUT, Audio, Transcriber, Unusable

PLATFORM = Platform(
    name="Google Cloud Speech-to-Text",
    kind="backend",
    docs="https://docs.cloud.google.com/speech-to-text/docs/reference/rest/v1/speech/recognize",
    tested="fake",
)
SCOPE = "https://www.googleapis.com/auth/cloud-platform"
ENCODINGS = {"audio/ogg": "OGG_OPUS", "audio/webm": "WEBM_OPUS"}


@dataclass(frozen=True)
class GoogleSpeech:
    max_seconds: ClassVar[int] = 60
    http: httpx.AsyncClient
    tokens: Tokens

    async def transcribe(self, audio: Audio) -> str:
        if audio.media_type not in ENCODINGS:
            raise Unusable("Google cannot read this kind of recording.")
        token = await self.tokens.get(datetime.now(UTC))
        request = self.http.build_request(
            "POST",
            "https://speech.googleapis.com/v1/speech:recognize",
            json={
                "config": {
                    "encoding": ENCODINGS[audio.media_type],
                    "sampleRateHertz": 48000,
                    "languageCode": "en-IN",
                    "alternativeLanguageCodes": ["hi-IN"],
                    "enableAutomaticPunctuation": True,
                },
                "audio": {"content": base64.b64encode(audio.data).decode()},
            },
            headers={"Authorization": f"Bearer {token}"},
            timeout=TIMEOUT,
        )
        response = await call(PLATFORM.name, self.http, request)
        try:
            answer = cast(dict[str, Any], response.json())
            # Audio without speech has no results at all.
            results = answer.get("results", [])
            return "".join(result["alternatives"][0]["transcript"] for result in results).strip()
        except (ValueError, AttributeError, LookupError, TypeError):
            raise PlatformError(PLATFORM.name, response.status_code, "unexpected_answer") from None


def connect(http: httpx.AsyncClient) -> Transcriber:
    return GoogleSpeech(http, gcp.tokens(http, gcp.Settings.read(), SCOPE))
