"""Build folders and image archives: read only from the files folder, and with no links in them."""

from __future__ import annotations

import io
import os
import tarfile
from pathlib import Path, PurePosixPath
from typing import Any

from app.cloud.containers.errors import ContainerError, ContainerRefused
from app.cloud.containers.settings_containers import ContainerSettings

MIB = 1024 * 1024


def inside_files_dir(path: Path, settings: ContainerSettings, *, must_be_dir: bool) -> Path:
    """A relative path starts in the files folder. Anything that resolves outside it is refused."""
    base = settings.container_files_dir
    if not base:
        raise ContainerRefused(
            "Building and loading images is off: set CONTAINER_FILES_DIR to a folder first."
        )
    root = Path(base).resolve()
    target = Path(path)
    if not target.is_absolute():
        target = root / target
    resolved = target.resolve()
    try:
        resolved.relative_to(root)
    except ValueError:
        raise ContainerRefused("That path is outside the files folder.") from None
    if must_be_dir and not resolved.is_dir():
        raise ContainerError("The build folder is not a folder inside the files folder.")
    if not must_be_dir and not resolved.is_file():
        raise ContainerError("The image archive is not a file inside the files folder.")
    return resolved


def dockerfile_ok(name: str) -> bool:
    """The Dockerfile name is a plain path inside the build folder."""
    if not name or len(name) > 255:
        return False
    path = PurePosixPath(name)
    return not path.is_absolute() and ".." not in path.parts and name != "."


def archive(root: Path, dockerfile: str, max_bytes: int) -> bytes:
    """Tar the build folder in memory. Links are refused, so nothing outside the folder can be read
    in."""
    if not dockerfile_ok(dockerfile):
        raise ContainerError("The Dockerfile name must be a plain path inside the build folder.")
    buf = io.BytesIO()
    total = 0
    found = False
    with tarfile.open(fileobj=buf, mode="w") as tar:
        for dirpath, dirnames, filenames in os.walk(root, followlinks=False):
            dirnames.sort()
            for entry in sorted(dirnames + filenames):
                full = Path(dirpath, entry)
                rel = full.relative_to(root).as_posix()
                if full.is_symlink():
                    raise ContainerError(
                        "The build folder has a link in it: remove the link first."
                    )
                if full.is_file():
                    total += full.stat().st_size
                    if total > max_bytes:
                        raise ContainerError(
                            f"The build folder is larger than {max_bytes // MIB} MB."
                        )
                elif not full.is_dir():
                    raise ContainerError(
                        "The build folder has a special file in it, which cannot be sent."
                    )
                tar.add(full, arcname=rel, recursive=False, filter=_plain)
                found = found or rel == dockerfile
    if not found:
        raise ContainerError("The Dockerfile is not in the build folder.")
    return buf.getvalue()


def _plain(info: tarfile.TarInfo) -> Any:
    """Owner, group and time are fixed, so the same folder makes the same archive."""
    info.uid = info.gid = 0
    info.uname = info.gname = ""
    info.mtime = 0
    return info
