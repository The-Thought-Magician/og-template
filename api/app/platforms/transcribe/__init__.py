"""Speech to text. TRANSCRIBE_PROVIDER picks the file, and without it there is none.

Our own, `whisper_cpp`, runs on this computer. Audio is only ever held in memory.
"""

from dataclasses import dataclass
from typing import ClassVar, Protocol

import httpx

from app.platforms import PlatformError, read_answer

MAX_SECONDS = 300
# Telegram lets a bot download at most 20 MB, and the web page is held to the same.
MAX_BYTES = 20_000_000
# How long a platform may take to answer one request.
TIMEOUT = 120.0
EXTENSIONS = {
    "audio/ogg": "ogg",
    "audio/webm": "webm",
    "audio/mp4": "m4a",
    "audio/mpeg": "mp3",
    "audio/wav": "wav",
}


@dataclass(frozen=True)
class Audio:
    data: bytes
    # One of EXTENSIONS.
    media_type: str

    @property
    def part(self) -> tuple[str, bytes, str]:
        """The file of a multipart request."""
        return f"note.{EXTENSIONS[self.media_type]}", self.data, self.media_type


class Unusable(Exception):
    """This note cannot be turned into text. The message is for the owner."""


def too_long(seconds: int) -> str:
    minutes = "1 minute" if seconds == 60 else f"{seconds // 60} minutes"
    return f"That voice note is longer than {minutes}. Send a shorter one."


class Transcriber(Protocol):
    # The longest note it takes.
    max_seconds: ClassVar[int]

    async def transcribe(self, audio: Audio) -> str:
        """The words, or "" when there are none."""
        ...


def words(platform: str, response: httpx.Response, *path: str | int) -> str:
    """The text in a JSON answer."""
    found = read_answer(platform, response, *path)
    if not isinstance(found, str):
        raise PlatformError(platform, response.status_code, "unexpected_answer")
    return found.strip()
