"""The code of a function: the zip as sent, checked, then unpacked into a build folder in the files
folder.

The folder is built into an image on top of the runtime's base image, and the image runs the
function.
A zip with a link in it, a name that climbs out of the folder, or a file that is too big is refused.
"""

from __future__ import annotations

import base64
import binascii
import hashlib
import io
import shutil
import stat
import zipfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from app.cloud.compute.amazon_functions_common import invalid, too_large
from app.cloud.containers.spec import check_image

MIB = 1024 * 1024
MAX_ENTRIES = 10000
CHUNK = 256 * 1024
DOCKERFILE = "Dockerfile"
# The runtime's base image copies the unpacked code to this folder, which the image sets in its
# variables.
COPY_LINE = "COPY . ${LAMBDA_TASK_ROOT}"
# The layers are merged in one folder of the build context, which the function's own files cannot
# use.
LAYER_DIR = ".layers"
LAYER_COPY = f"COPY {LAYER_DIR}/opt/ /opt/"


@dataclass(frozen=True)
class Code:
    """One zip of code: its bytes, the SHA-256 of them in hex, and their size."""

    data: bytes
    sha256: str
    size: int


def decode(value: Any, max_mb: int) -> Code:
    """The ZipFile of a call, which is base64 text in the JSON body, checked for size."""
    if not isinstance(value, str):
        raise invalid("ZipFile is the zip of the code, as base64 text.")
    try:
        data = base64.b64decode(value, validate=True)
    except (binascii.Error, ValueError):
        raise invalid("ZipFile is not base64 text.") from None
    if len(data) > max_mb * MIB:
        raise too_large(f"The code zip is larger than {max_mb} MB.")
    return Code(data=data, sha256=hashlib.sha256(data).hexdigest(), size=len(data))


def member_path(name: str) -> str:
    """A file name in the zip, as a plain relative path. Absolute names, climbing names and empty
    parts are refused."""
    if not name or "\x00" in name or "\\" in name or name.startswith("/"):
        raise invalid("The code zip has a file name that is not allowed.")
    pieces = name.split("/")
    if pieces[-1] == "":
        pieces = pieces[:-1]
    if not pieces or any(p in ("", ".", "..") for p in pieces):
        raise invalid("The code zip has a file name that is not allowed.")
    return "/".join(pieces)


def open_zip(
    data: bytes, max_unzipped_mb: int
) -> tuple[zipfile.ZipFile, list[tuple[zipfile.ZipInfo, str, int]]]:
    """Opens the zip and lists its files with their paths and modes. Links and oversize zips are
    refused first."""
    try:
        archive = zipfile.ZipFile(io.BytesIO(data))
    except zipfile.BadZipFile:
        raise invalid("ZipFile is not a zip file.") from None
    infos = archive.infolist()
    if len(infos) > MAX_ENTRIES:
        raise invalid(f"The code zip holds more than {MAX_ENTRIES} entries.")
    files: list[tuple[zipfile.ZipInfo, str, int]] = []
    total = 0
    for info in infos:
        mode = (info.external_attr >> 16) & 0xFFFF
        if stat.S_ISLNK(mode):
            raise invalid("The code zip has a link in it, and links are not allowed.")
        rel = member_path(info.filename)
        if info.is_dir():
            continue
        total += info.file_size
        if total > max_unzipped_mb * MIB:
            raise too_large(f"The unpacked code is larger than {max_unzipped_mb} MB.")
        files.append((info, rel, mode))
    return archive, files


def unpack(
    archive: zipfile.ZipFile, files: list[tuple[zipfile.ZipInfo, str, int]], target: Path
) -> None:
    """Writes each file under `target`, and checks each path is still inside it after it is
    resolved."""
    root = target.resolve()
    for info, rel, mode in files:
        dest = (root / rel).resolve()
        if not dest.is_relative_to(root):
            raise invalid("The code zip has a file name that is not allowed.")
        dest.parent.mkdir(parents=True, exist_ok=True)
        try:
            with archive.open(info) as src, dest.open("wb") as out:
                while chunk := src.read(CHUNK):
                    out.write(chunk)
        except (RuntimeError, NotImplementedError, zipfile.BadZipFile):
            # An encrypted or unknown-method entry: its bytes cannot be read here.
            raise invalid("The code zip has a file that cannot be read.") from None
        # Keep the execute bit of the zip, so a custom runtime's bootstrap still runs.
        dest.chmod(0o755 if mode & 0o111 else 0o644)


def dockerfile_text(base: str, layered: bool = False) -> str:
    """The image: the base of the runtime, with the code copied in, and the layers copied to /opt
    when there are any.

    The base is a setting, not a client's text.
    """
    check_image(base)
    lines = [f"FROM {base}", COPY_LINE]
    if layered:
        lines.append(LAYER_COPY)
    return "\n".join(lines) + "\n"


def build_context(
    files_dir: Path,
    key: str,
    code: Code,
    base: str,
    max_unzipped_mb: int,
    layers: tuple[bytes, ...] = (),
) -> Path:
    """Unpacks the code and its layers into `<files_dir>/functions/<key>/context`, and writes the
    Dockerfile beside it.

    `key` is a short hash of the function and its code, so the folder is the one for that code only.
    The layers go, in order, to `.layers/opt`, and their files and the function's together stay
    under the one limit.
    """
    folder = files_dir / "functions" / key
    shutil.rmtree(folder, ignore_errors=True)
    context = folder / "context"
    context.mkdir(parents=True)
    archive, files = open_zip(code.data, max_unzipped_mb)
    try:
        if any(rel.split("/")[0] == LAYER_DIR for _, rel, _ in files):
            raise invalid("The code zip has a file name that is not allowed.")
        total = sum(info.file_size for info, _, _ in files)
        opened = [open_zip(data, max_unzipped_mb) for data in layers]
        try:
            total += sum(info.file_size for _, layer_files in opened for info, _, _ in layer_files)
            if total > max_unzipped_mb * MIB:
                raise too_large(
                    f"The unpacked code and layers are larger than {max_unzipped_mb} MB."
                )
            unpack(archive, files, context)
            if layers:
                opt = context / LAYER_DIR / "opt"
                opt.mkdir(parents=True)
                for layer_archive, layer_files in opened:
                    unpack(layer_archive, layer_files, opt)
        finally:
            for layer_archive, _ in opened:
                layer_archive.close()
    finally:
        archive.close()
    # Written last, so a file named Dockerfile in the zip cannot replace the one that builds the
    # image.
    (context / DOCKERFILE).write_text(dockerfile_text(base, layered=bool(layers)), encoding="utf-8")
    return context


def folder_key(function: str, sha256: str) -> str:
    """A short, lower-case folder name made of the function and the code's hash, with no client text
    in it."""
    return hashlib.sha256(f"{function}:{sha256}".encode()).hexdigest()[:24]


def image_prefix(function: str) -> str:
    """The start of every image tag of one function: the same for all its codes."""
    return f"ourcloud-fn-{hashlib.sha256(function.encode()).hexdigest()[:12]}"


def image_tag(function: str, sha256: str) -> str:
    """The image tag of one code of one function: lower case, and the same for the same code."""
    return f"{image_prefix(function)}:{sha256[:16]}"
