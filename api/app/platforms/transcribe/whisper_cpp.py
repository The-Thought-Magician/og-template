"""Our own speech to text: whisper.cpp on this computer. Nothing leaves it.

ffmpeg decodes and whisper-cli transcribes, each a short process that ends after the note, so its
memory is given back. Audio goes through pipes, so there is no file to remove, even after a crash.
`uv run python -m scripts.get_whisper` downloads and builds what this needs.
"""

import asyncio
import io
import os
import re
import signal
import wave
from array import array
from dataclasses import dataclass, field
from pathlib import Path
from typing import ClassVar

import httpx
from pydantic import Field

from app.platforms import PlatformError, PlatformSettings
from app.platforms.transcribe import MAX_SECONDS, Audio, Transcriber, Unusable, too_long

NAME = "whisper.cpp"
HOME = Path.home() / ".local/share/og-transcribe"
MODEL = "ggml-small.bin"
RATE = 16_000
# Quieter than this throughout is silence, where the model invents words.
QUIET = 200
# Shorter than the 300 seconds the web proxy waits.
SECONDS_TO_RUN = 240.0
# A recorder stopped at the limit runs slightly over it.
GRACE = 5
MEMORY = 1536 * 1024 * 1024
# Labels such as (music) are not words when a line holds nothing else.
LABELS = re.compile(r"(\s*(\[[^\]]*\]|\([^)]*\)|\*[^*]*\*))+\s*")
UNREADABLE = "I could not read that voice note."


class Settings(PlatformSettings):
    whisper_cpp_bin: Path = HOME / "whisper-cli"
    whisper_cpp_model: Path = HOME / MODEL
    whisper_cpp_threads: int = Field(default=4, ge=1)


async def _run(command: list[str], data: bytes) -> tuple[int, bytes]:
    """One program, with its memory and time capped even if this process dies."""
    process = await asyncio.create_subprocess_exec(
        "timeout",
        "--signal=KILL",
        str(SECONDS_TO_RUN),
        "prlimit",
        f"--as={MEMORY}",
        *command,
        stdin=asyncio.subprocess.PIPE,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.DEVNULL,
        # The programs parse outside data and need none of our secrets.
        # Fewer arenas, as each one reserves address space that counts against the cap.
        env={"PATH": os.environ.get("PATH", os.defpath), "MALLOC_ARENA_MAX": "2"},
        start_new_session=True,
    )
    try:
        output, _ = await process.communicate(data)
    finally:
        if process.returncode is None:
            os.killpg(process.pid, signal.SIGKILL)
            await process.wait()
    assert process.returncode is not None
    return process.returncode, output


def _failed(code: int) -> PlatformError:
    # timeout(1) answers 124, or dies by the signal it sends.
    reason = "timeout" if code in (124, 137, -signal.SIGKILL) else f"exit_{code}"
    return PlatformError(NAME, code=reason)


def _wav(samples: bytes) -> bytes:
    found = io.BytesIO()
    with wave.open(found, "wb") as out:
        out.setnchannels(1)
        out.setsampwidth(2)
        out.setframerate(RATE)
        out.writeframes(samples)
    return found.getvalue()


@dataclass(frozen=True)
class WhisperCpp:
    max_seconds: ClassVar[int] = MAX_SECONDS
    settings: Settings
    # One note at a time, so two cannot take twice the memory.
    busy: asyncio.Lock = field(default_factory=asyncio.Lock)

    async def _decode(self, audio: Audio) -> bytes:
        code, samples = await _run(
            [
                "ffmpeg", "-v", "error", "-protocol_whitelist", "pipe", "-i", "pipe:0",
                "-t", str(MAX_SECONDS + GRACE + 1), "-vn", "-ac", "1", "-ar", str(RATE),
                "-f", "s16le", "pipe:1",
            ],
            audio.data,
        )  # fmt: skip
        # 126 and 127 mean ffmpeg did not run, which says nothing about the note.
        if code in (124, 126, 127, 137, -signal.SIGKILL):
            raise _failed(code)
        if code:
            raise Unusable(UNREADABLE)
        return samples

    async def transcribe(self, audio: Audio) -> str:
        async with self.busy:
            samples = await self._decode(audio)
            if len(samples) > (MAX_SECONDS + GRACE) * RATE * 2:
                raise Unusable(too_long(MAX_SECONDS))
            if not samples or max(map(abs, array("h", samples))) < QUIET:
                return ""
            code, output = await _run(
                [
                    str(self.settings.whisper_cpp_bin),
                    "-m", str(self.settings.whisper_cpp_model),
                    "-t", str(self.settings.whisper_cpp_threads),
                    "-l", "auto",
                    "--no-prints", "--no-timestamps", "--suppress-nst",
                    "-f", "-",
                ],
                _wav(samples),
            )  # fmt: skip
        if code:
            raise _failed(code)
        # Silence inside a note is printed as this, between the words.
        lines = output.decode(errors="replace").replace("[BLANK_AUDIO]", "\n").splitlines()
        said = (line.strip() for line in lines if not LABELS.fullmatch(line))
        return "\n".join(line for line in said if line)


def connect(http: httpx.AsyncClient) -> Transcriber:
    settings = Settings.read()
    if not settings.whisper_cpp_bin.is_file() or not settings.whisper_cpp_model.is_file():
        raise ValueError(
            "whisper.cpp is not downloaded. In api/, run: uv run python -m scripts.get_whisper"
        )
    return WhisperCpp(settings)
