"""The owner's download command, with a stand-in network and compiler."""

import functools
import hashlib
import io
import runpy
import subprocess
import tarfile
from collections.abc import Callable
from pathlib import Path

import httpx
import pytest

from app.platforms.transcribe import whisper_cpp
from scripts import get_whisper

MODEL = b"model weights"


# Packed once: the archive holds the time, so a second one could have another hash.
@functools.cache
def archive() -> bytes:
    data = io.BytesIO()
    with tarfile.open(fileobj=data, mode="w:gz") as tar:
        entry = tarfile.TarInfo(f"whisper.cpp-{get_whisper.VERSION}/CMakeLists.txt")
        entry.size = 2
        tar.addfile(entry, io.BytesIO(b"ok"))
    return data.getvalue()


def digest(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


@pytest.fixture
def pinned(monkeypatch: pytest.MonkeyPatch) -> list[list[str]]:
    monkeypatch.setattr(get_whisper, "SOURCE_SHA256", digest(archive()))
    monkeypatch.setattr(get_whisper, "MODEL_SHA256", digest(MODEL))
    ran: list[list[str]] = []

    def run(command: list[str], check: bool) -> None:
        assert check
        ran.append(command)
        if command[1] == "--build":
            built = Path(command[2]) / "bin"
            built.mkdir(parents=True)
            (built / "whisper-cli").write_bytes(b"program")

    monkeypatch.setattr(subprocess, "run", run)
    monkeypatch.setattr("shutil.which", lambda name: f"/usr/bin/{name}")
    return ran


def network(answer: Callable[[str], bytes], asked: list[str]) -> httpx.Client:
    def handle(request: httpx.Request) -> httpx.Response:
        asked.append(str(request.url))
        return httpx.Response(200, content=answer(str(request.url)))

    return httpx.Client(transport=httpx.MockTransport(handle))


def right(url: str) -> bytes:
    return archive() if url.endswith(".tar.gz") else MODEL


def test_downloads_the_pinned_files_and_builds_the_program(
    pinned: list[list[str]], tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    asked: list[str] = []
    assert get_whisper.get(tmp_path, network(right, asked)) == 0
    assert asked == [get_whisper.SOURCE_URL, get_whisper.MODEL_URL]
    assert (tmp_path / "whisper-cli").read_bytes() == b"program"
    assert (tmp_path / "whisper-cli").stat().st_mode & 0o111
    assert (tmp_path / whisper_cpp.MODEL).read_bytes() == MODEL
    # The source and build folders are removed.
    assert sorted(p.name for p in tmp_path.iterdir()) == [whisper_cpp.MODEL, "whisper-cli"]
    assert "TRANSCRIBE_PROVIDER=whisper_cpp" in capsys.readouterr().out

    # A second run downloads and builds nothing.
    again: list[str] = []
    pinned.clear()
    assert get_whisper.get(tmp_path, network(right, again)) == 0
    assert (again, pinned) == ([], [])


@pytest.mark.parametrize("bad", [".tar.gz", ".bin"])
def test_a_file_with_another_hash_is_not_kept(
    pinned: list[list[str]], tmp_path: Path, bad: str, capsys: pytest.CaptureFixture[str]
) -> None:
    def answer(url: str) -> bytes:
        return b"changed" if url.endswith(bad) else right(url)

    assert get_whisper.get(tmp_path, network(answer, [])) == 1
    assert "hash" in capsys.readouterr().err
    assert not (tmp_path / whisper_cpp.MODEL).exists()
    assert not list(tmp_path.glob("*.part"))
    if bad == ".tar.gz":
        assert pinned == []


def test_a_refused_download_is_said_plainly(
    pinned: list[list[str]], tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    client = httpx.Client(transport=httpx.MockTransport(lambda _: httpx.Response(404)))
    assert get_whisper.get(tmp_path, client) == 1
    assert "404" in capsys.readouterr().err


def test_missing_build_tools_are_named(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr("shutil.which", lambda name: None if name == "cmake" else name)
    assert get_whisper.get(tmp_path, network(right, [])) == 1
    assert "cmake" in capsys.readouterr().err


def test_main_uses_the_folder_the_engine_reads(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: list[Path] = []

    def get(folder: Path, client: httpx.Client) -> int:
        seen.append(folder)
        return 0

    monkeypatch.setattr(get_whisper, "get", get)
    assert get_whisper.main() == 0
    assert seen == [whisper_cpp.HOME]


def test_running_the_module_exits_with_its_result(monkeypatch: pytest.MonkeyPatch) -> None:
    # Without the tools it stops before it downloads anything.
    monkeypatch.setattr("shutil.which", lambda name: None)
    with pytest.raises(SystemExit) as caught:
        runpy.run_path(get_whisper.__file__, run_name="__main__")
    assert caught.value.code == 1
