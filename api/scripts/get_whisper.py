"""Download and build our own speech to text, outside the repository. See docs/assistant.md.

Needs cmake, a C++ compiler and ffmpeg. Both downloads are pinned by their SHA-256.
"""

import hashlib
import shutil
import subprocess
import sys
import tarfile
import tempfile
from pathlib import Path

import httpx

from app.platforms.transcribe import whisper_cpp

VERSION = "1.9.6"
SOURCE_URL = f"https://github.com/ggml-org/whisper.cpp/archive/refs/tags/v{VERSION}.tar.gz"
SOURCE_SHA256 = "7ab15dc88022d2425ad94dcffd8abbf1b6d7018089b4e48d6b40780738e0b445"
MODEL_URL = (
    "https://huggingface.co/ggerganov/whisper.cpp/resolve/"
    f"5359861c739e955e79d9a303bcbc70fb988958b1/{whisper_cpp.MODEL}"
)
MODEL_SHA256 = "1be3a9b2063867b937e64e2ec7483364a79917e157fa98c5d94b5c1fffea987b"
TOOLS = ("cmake", "c++", "ffmpeg", "prlimit", "timeout")


class Failed(Exception):
    """The message is for the owner."""


def _download(client: httpx.Client, url: str, sha256: str, to: Path) -> None:
    part = to.with_name(f"{to.name}.part")
    found = hashlib.sha256()
    try:
        with client.stream("GET", url, follow_redirects=True) as response:
            if not response.is_success:
                raise Failed(f"The download of {url} was refused, status {response.status_code}.")
            with part.open("wb") as file:
                for chunk in response.iter_bytes():
                    found.update(chunk)
                    file.write(chunk)
        if found.hexdigest() != sha256:
            raise Failed(f"{url} does not have the expected hash, so it was not kept.")
        part.replace(to)
    finally:
        part.unlink(missing_ok=True)


def _build(client: httpx.Client, folder: Path) -> None:
    with tempfile.TemporaryDirectory(dir=folder) as work:
        source = Path(work) / "source.tar.gz"
        print("Downloading whisper.cpp")
        _download(client, SOURCE_URL, SOURCE_SHA256, source)
        with tarfile.open(source) as tar:
            tar.extractall(work, filter="data")
        code = Path(work) / f"whisper.cpp-{VERSION}"
        build = Path(work) / "build"
        print("Building it, which takes a few minutes")
        options = ["-DCMAKE_BUILD_TYPE=Release", "-DBUILD_SHARED_LIBS=OFF"]
        options.append("-DWHISPER_BUILD_TESTS=OFF")
        for command in (
            ["cmake", "-S", str(code), "-B", str(build), *options],
            ["cmake", "--build", str(build), "-j", "4", "--target", "whisper-cli"],
        ):
            subprocess.run(command, check=True)
        shutil.copy(build / "bin" / "whisper-cli", folder / "whisper-cli.part")
    (folder / "whisper-cli.part").chmod(0o755)
    (folder / "whisper-cli.part").replace(folder / "whisper-cli")


def get(folder: Path, client: httpx.Client) -> int:
    missing = [name for name in TOOLS if shutil.which(name) is None]
    if missing:
        print(f"Install these first: {', '.join(missing)}.", file=sys.stderr)
        return 1
    folder.mkdir(parents=True, exist_ok=True)
    model = folder / whisper_cpp.MODEL
    try:
        if not (folder / "whisper-cli").exists():
            _build(client, folder)
        if not model.exists():
            print("Downloading the model, about 490 MB")
            _download(client, MODEL_URL, MODEL_SHA256, model)
    except (Failed, httpx.HTTPError, subprocess.CalledProcessError) as error:
        print(error, file=sys.stderr)
        return 1
    print("Done. Set TRANSCRIBE_PROVIDER=whisper_cpp in api/.env and restart.")
    return 0


def main() -> int:
    with httpx.Client(timeout=60) as client:
        return get(whisper_cpp.HOME, client)


if __name__ == "__main__":
    sys.exit(main())
