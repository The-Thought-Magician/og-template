"""Copies between the files folder and a container or volume: paths checked, tars made and read with
limits, no links.

Nothing is followed out of the files folder, and a copy out is never written over an existing name.
"""

from __future__ import annotations

import io
import os
import re
import shutil
import tarfile
from pathlib import Path, PurePosixPath

from app.cloud.containers.errors import ContainerError, ContainerRefused
from app.cloud.containers.settings_containers import ContainerSettings
from app.cloud.containers.spec import PATH_RE

MIB = 1024 * 1024
NOT_IN_CONTAINER = ("/proc", "/sys", "/dev", "/run", "/var/run")
# Inside a volume: plain names joined by slashes, at most 32 levels deep, and no root.
VOLUME_RE = re.compile(r"[A-Za-z0-9._-]{1,255}(?:/[A-Za-z0-9._-]{1,255}){0,31}")
OFF = "Copying files is off: set CONTAINER_FILES_DIR to a folder first."
OUTSIDE = "That path is outside the files folder."
NOT_IN_FILES = "That file or folder is not in the files folder."
EXISTS = "A file or folder already has that name in the files folder, so nothing was copied."
PART_IS_FILE = "A part of that path is a file, not a folder, so nothing was copied."
LINK = "A link in that path is not followed, so nothing was copied."
SPECIAL = "The copied folder has a link or a special file in it, which is not copied."
BAD_CONTAINER_PATH = (
    "A path in the container is an absolute path of letters, digits, dots, dashes and slashes."
)
SYSTEM_FOLDER = "That folder of the container is a system folder, so nothing is copied there."
BAD_VOLUME_PATH = (
    "A path in the volume is relative, such as reports/2027.csv, with letters, digits, dots, "
    "dashes and underscores."
)
BAD_COPY = "The copy from the container could not be read."
WRITE_FAILED = "Could not write the copy into the files folder, so nothing was kept."


def too_big(cap: int) -> str:
    return f"The copy is larger than {cap // MIB} MB, so nothing was copied."


def root_dir(settings: ContainerSettings) -> Path:
    """The files folder, resolved once. Off when it is not set."""
    if not settings.container_files_dir:
        raise ContainerRefused(OFF)
    return Path(settings.container_files_dir).resolve()


def host_source(path: str, settings: ContainerSettings) -> Path:
    """An existing file or folder inside the files folder, given by a relative path."""
    root = root_dir(settings)
    src = _under(root, _relative_parts(path))
    if not src.exists():
        raise ContainerError(NOT_IN_FILES)
    return src


def host_dest(path: str, settings: ContainerSettings) -> Path:
    """A new name inside the files folder. Its folders may be new; a name that exists is refused."""
    root = root_dir(settings)
    parts = _relative_parts(path)
    target = _under(root, parts)
    for i in range(1, len(parts)):
        part = root.joinpath(*parts[:i])
        if part.exists() and not part.is_dir():
            raise ContainerError(PART_IS_FILE)
    if os.path.lexists(target):
        raise ContainerError(EXISTS)
    return target


def container_path(path: str) -> str:
    """An absolute path in the container, such as /app/data. The root, dots and system folders are
    refused."""
    if not isinstance(path, str) or not PATH_RE.fullmatch(path) or "//" in path:
        raise ContainerError(BAD_CONTAINER_PATH)
    clean = path.rstrip("/")
    if not clean or any(p in (".", "..") for p in clean.split("/")[1:]):
        raise ContainerError(BAD_CONTAINER_PATH)
    if any(clean == r or clean.startswith(r + "/") for r in NOT_IN_CONTAINER):
        raise ContainerRefused(SYSTEM_FOLDER)
    return clean


def volume_path(path: str) -> str:
    """A relative path inside a volume. Dots and a leading slash are refused."""
    if (
        not isinstance(path, str)
        or not VOLUME_RE.fullmatch(path)
        or any(p in (".", "..") for p in path.split("/"))
    ):
        raise ContainerError(BAD_VOLUME_PATH)
    return path


def owner_of(user: str) -> tuple[int, int]:
    """The numbers of a container's user, such as 65532:65532. A user by name has no number here, so
    it is owned by root."""
    uid, _, gid = user.partition(":")
    if uid.isdigit() and (gid == "" or gid.isdigit()):
        return int(uid), int(gid or 0)
    return 0, 0


def tar_host(
    src: Path, name: str, prefix: tuple[str, ...], owner: tuple[int, int], cap: int
) -> tuple[bytes, int]:
    """A tar of one file or folder called `name`, inside the folders in `prefix`. Returns the tar
    and the content's size.

    The size is counted while the tree is read, so a copy over the cap is refused before a big tar
    is built.
    """
    buf = io.BytesIO()
    used = [0]
    with tarfile.open(fileobj=buf, mode="w") as tar:
        for i in range(1, len(prefix) + 1):
            tar.addfile(_info("/".join(prefix[:i]), owner, directory=True))
        _add(tar, src, "/".join((*prefix, name)), owner, cap, used)
    return buf.getvalue(), used[0]


def text_tar(rel: str, data: bytes, owner: tuple[int, int]) -> bytes:
    """A tar of one file at `rel` inside a volume, with its folders first. The file is mode 0600, so
    only its owner reads it."""
    *folders, name = rel.split("/")
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w") as tar:
        for i in range(1, len(folders) + 1):
            tar.addfile(_info("/".join(folders[:i]), owner, directory=True))
        info = _info("/".join((*folders, name)), owner, size=len(data))
        info.mode = 0o600
        tar.addfile(info, io.BytesIO(data))
    return buf.getvalue()


def unpack(data: bytes, dest: Path) -> int:
    """Writes a copy from a container to `dest`, a name that does not exist yet. Returns the
    content's size.

    The top name of the copy becomes `dest`. Every member is checked before the first file is
    written.
    """
    tar = _open(data)
    with tar:
        try:
            members = [(_rel_parts(m), m) for m in tar.getmembers()]
        except tarfile.TarError:
            raise ContainerError(BAD_COPY) from None
        total = 0
        try:
            for rel, m in members:
                target = dest.joinpath(*rel)
                if m.isdir():
                    target.mkdir(parents=True, exist_ok=True)
                    continue
                target.parent.mkdir(parents=True, exist_ok=True)
                src = tar.extractfile(m)
                assert src is not None  # _rel_parts lets only regular files and folders through
                fd = os.open(target, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o644)
                with src, os.fdopen(fd, "wb") as out:
                    shutil.copyfileobj(src, out)
                total += m.size
        except OSError:
            _drop(dest)
            raise ContainerError(WRITE_FAILED) from None
    return total


def _relative_parts(path: str) -> tuple[str, ...]:
    """A path inside the files folder: relative, with no dots, and at most 1024 characters."""
    if not isinstance(path, str) or not path or len(path) > 1024 or "\x00" in path:
        raise ContainerError(
            "A path in the files folder is a relative path of 1024 characters at most."
        )
    if path.startswith("/"):
        raise ContainerRefused(OUTSIDE)
    parts = tuple(p for p in path.split("/") if p)
    if not parts or any(p in (".", "..") for p in parts):
        raise ContainerRefused(OUTSIDE)
    return parts


def _under(root: Path, parts: tuple[str, ...]) -> Path:
    """Walks the parts from the folder. A link on the way is refused, so nothing is followed out of
    the folder."""
    cur = root
    for part in parts:
        cur = cur / part
        if cur.is_symlink():
            raise ContainerRefused(LINK)
    return cur


def _info(
    name: str, owner: tuple[int, int], *, size: int = 0, directory: bool = False
) -> tarfile.TarInfo:
    """Owner, group and time are fixed, so the same folder makes the same tar."""
    info = tarfile.TarInfo(name)
    info.type = tarfile.DIRTYPE if directory else tarfile.REGTYPE
    info.size = 0 if directory else size
    info.mode = 0o755 if directory else 0o644
    info.uid, info.gid = owner
    info.uname = info.gname = ""
    info.mtime = 0
    return info


def _add(
    tar: tarfile.TarFile, path: Path, name: str, owner: tuple[int, int], cap: int, used: list[int]
) -> None:
    if path.is_symlink() or not (path.is_file() or path.is_dir()):
        raise ContainerError(SPECIAL)
    if path.is_dir():
        tar.addfile(_info(name, owner, directory=True))
        with os.scandir(path) as entries:
            children = sorted(entries, key=lambda e: e.name)
        for child in children:
            _add(tar, Path(child.path), f"{name}/{child.name}", owner, cap, used)
        return
    size = path.stat().st_size
    used[0] += size
    if used[0] > cap:
        raise ContainerRefused(too_big(cap))
    with path.open("rb") as handle:
        tar.addfile(_info(name, owner, size=size), handle)


def _open(data: bytes) -> tarfile.TarFile:
    try:
        return tarfile.open(fileobj=io.BytesIO(data), mode="r:")
    except tarfile.TarError:
        raise ContainerError(BAD_COPY) from None


def _rel_parts(member: tarfile.TarInfo) -> tuple[str, ...]:
    """The path of a member below the copy's top name. Links, devices and absolute or dotted names
    are refused."""
    parts = PurePosixPath(member.name).parts
    if (
        not parts
        or member.name.startswith("/")
        or ".." in parts
        or not (member.isfile() or member.isdir())
    ):
        raise ContainerError(SPECIAL)
    return parts[1:]


def _drop(dest: Path) -> None:
    """Removes what a failed copy wrote. The name did not exist before, so nothing else is
    removed."""
    if dest.is_dir() and not dest.is_symlink():
        shutil.rmtree(dest, ignore_errors=True)
    elif dest.is_file():
        dest.unlink(missing_ok=True)
