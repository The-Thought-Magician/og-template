"""Our own speech to text. ffmpeg and whisper-cli are stand-ins, so CI needs neither."""

import asyncio
import os
import sys
from array import array
from collections.abc import Callable
from pathlib import Path

import httpx
import pytest

from app.platforms import PlatformError, connect
from app.platforms.transcribe import Audio, Transcriber, Unusable, whisper_cpp

NOTE = Audio(b"fake opus", "audio/ogg")
LOUD = array("h", [8000, -8000] * 8000).tobytes()  # one second


def program(path: Path, code: str) -> None:
    path.write_text(f"#!{sys.executable}\nimport os, sys, time\nfrom pathlib import Path\n{code}\n")
    path.chmod(0o755)


@pytest.fixture
def folder(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    (tmp_path / "pcm").write_bytes(LOUD)
    program(
        tmp_path / "ffmpeg",
        f"""Path({str(tmp_path / "ffmpeg.args")!r}).write_text(" ".join(sys.argv[1:]))
if sys.stdin.buffer.read() != b"fake opus":
    sys.exit(1)
sys.stdout.buffer.write(Path({str(tmp_path / "pcm")!r}).read_bytes())""",
    )
    program(
        tmp_path / "whisper-cli",
        f"""wav = sys.stdin.buffer.read()
Path({str(tmp_path / "whisper.args")!r}).write_text(" ".join(sys.argv[1:]))
Path({str(tmp_path / "whisper.env")!r}).write_text(" ".join(os.environ))
assert wav[:4] == b"RIFF"
sys.stdout.write(Path({str(tmp_path / "says")!r}).read_text())""",
    )
    (tmp_path / "says").write_text(" Call the bank.\n [BLANK_AUDIO]\n Tomorrow (at ten).\n")
    (tmp_path / "model.bin").write_bytes(b"model")
    monkeypatch.setenv("PATH", f"{tmp_path}{os.pathsep}{os.environ['PATH']}")
    monkeypatch.setenv("WHISPER_CPP_BIN", str(tmp_path / "whisper-cli"))
    monkeypatch.setenv("WHISPER_CPP_MODEL", str(tmp_path / "model.bin"))
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "123:test-token")
    return tmp_path


async def heard(audio: Audio = NOTE) -> str:
    async with httpx.AsyncClient() as http:
        return await connect("transcribe", "whisper_cpp", http, Transcriber).transcribe(audio)


async def test_the_words_come_back_without_sound_labels(folder: Path) -> None:
    assert await heard() == "Call the bank.\nTomorrow (at ten)."
    args = (folder / "whisper.args").read_text()
    assert f"-m {folder / 'model.bin'} -t 4 -l auto" in args
    assert args.endswith("-f -")
    # Audio goes through pipes only, and ffmpeg may open nothing else.
    ffmpeg = (folder / "ffmpeg.args").read_text()
    assert "-protocol_whitelist pipe -i pipe:0" in ffmpeg and ffmpeg.endswith("pipe:1")
    # The engine is given none of the app's secrets.
    assert "TELEGRAM_BOT_TOKEN" not in (folder / "whisper.env").read_text()


def names(folder: Path) -> set[str]:
    return {path.name for path in folder.rglob("*")}


async def test_nothing_is_written_to_disk(folder: Path) -> None:
    before = names(folder)
    await heard()
    assert names(folder) - before == {
        "ffmpeg.args",
        "whisper.args",
        "whisper.env",
    }


@pytest.mark.parametrize(
    "samples", [b"", array("h", [0] * 16000).tobytes(), array("h", [90, -90] * 8000).tobytes()]
)
async def test_silence_is_no_words_and_the_model_is_not_run(folder: Path, samples: bytes) -> None:
    (folder / "pcm").write_bytes(samples)
    assert await heard() == ""
    assert not (folder / "whisper.args").exists()


async def test_over_five_minutes_is_refused(folder: Path) -> None:
    # A recording stopped at five minutes, or a note reported as 300 seconds, runs a little over.
    (folder / "pcm").write_bytes(LOUD * 304)
    assert await heard()
    (folder / "pcm").write_bytes(LOUD * 305 + LOUD[:3200])
    with pytest.raises(Unusable, match="longer than 5 minutes"):
        await heard()


@pytest.mark.parametrize("code", [1, 183])
async def test_what_ffmpeg_cannot_read_is_unreadable(folder: Path, code: int) -> None:
    program(folder / "ffmpeg", f"sys.stdin.buffer.read(); sys.exit({code})")
    with pytest.raises(Unusable, match="could not read"):
        await heard()


async def test_an_ffmpeg_that_cannot_run_is_not_blamed_on_the_note(folder: Path) -> None:
    program(folder / "ffmpeg", "sys.exit(127)")
    with pytest.raises(PlatformError) as caught:
        await heard()
    assert caught.value.code == "exit_127"


@pytest.mark.parametrize(
    ("printed", "words"),
    [
        # Without timestamps the segments come on one line.
        (" [BLANK_AUDIO] [BLANK_AUDIO]", ""),
        (" (music) *coughs*\n", ""),
        (" Call Ravi. [BLANK_AUDIO]", "Call Ravi."),
    ],
)
async def test_sound_labels_are_never_words(folder: Path, printed: str, words: str) -> None:
    (folder / "says").write_text(printed)
    assert await heard() == words


async def test_a_failing_engine_is_a_platform_error(folder: Path) -> None:
    program(folder / "whisper-cli", "sys.stdin.buffer.read(); sys.exit(3)")
    with pytest.raises(PlatformError) as caught:
        await heard()
    assert (caught.value.platform, caught.value.code) == ("whisper.cpp", "exit_3")


@pytest.mark.parametrize("name", ["ffmpeg", "whisper-cli"])
async def test_a_slow_program_is_ended(
    folder: Path, name: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(whisper_cpp, "SECONDS_TO_RUN", 0.5)
    program(folder / name, "time.sleep(30)")
    with pytest.raises(PlatformError) as caught:
        await heard()
    assert caught.value.code == "timeout"


def written(path: Path) -> str:
    return path.read_text() if path.exists() else ""


def alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    return True


async def until(true: Callable[[], object]) -> None:
    # Another process is watched, so there is no event to wait on.
    for _ in range(1000):
        if true():
            return
        await asyncio.sleep(0.01)
    raise AssertionError("it did not happen")


async def test_cancelling_ends_the_program(folder: Path) -> None:
    pid = folder / "pid"
    code = f"Path({str(pid)!r}).write_text(str(os.getpid())); time.sleep(30)"
    program(folder / "whisper-cli", code)
    task = asyncio.create_task(heard())
    await until(lambda: written(pid))
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    await until(lambda: not alive(int(written(pid))))


async def test_memory_is_capped(folder: Path) -> None:
    program(folder / "whisper-cli", "sys.stdin.buffer.read(); bytearray(2_000_000_000)")
    with pytest.raises(PlatformError):
        await heard()


@pytest.mark.parametrize("missing", ["WHISPER_CPP_BIN", "WHISPER_CPP_MODEL"])
async def test_not_downloaded_yet_says_which_command(
    folder: Path, missing: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv(missing, str(folder / "nothing"))
    with pytest.raises(ValueError, match="scripts.get_whisper"):
        await heard()
