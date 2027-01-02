"""Runs a Cloud Build build: the source is unpacked, then each step runs in its own container, one
after another.

The source archive is read from the database when the build starts. It is unpacked into the files
folder
of the container driver, copied into a volume that every step mounts at /workspace, and the folder
is
removed when the build ends. A step is one job of the driver: its image must already be on this
machine,
and its output is kept in the build's log, which is cut to the limit in the settings.
"""

from __future__ import annotations

import asyncio
import hashlib
import io
import logging
import os
import re
import shutil
import tarfile
import time
import uuid
import zlib
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.cloud.compute import google_functions_builds as builds
from app.cloud.compute import google_functions_store as store
from app.cloud.compute import google_functions_values as x
from app.cloud.compute.settings_google_functions import GoogleFunctionsSettings
from app.cloud.compute.tables_google_functions import GoogleBuild
from app.cloud.containers import ContainerDriver, ContainerError, ContainerSpec, copying
from app.cloud.containers.settings_containers import ContainerSettings

log = logging.getLogger("app.cloud")
Sleep = Callable[[float], Awaitable[object]]
# The driver's longest job, so one step is never asked for more than it allows.
MAX_STEP_SECONDS = 3600
DEFAULT_SECONDS = 600
BOX_CPUS = 1.0
BOX_PIDS = 256
BOX_DISK_MB = 2048
TOP_ENTRIES_MAX = 512
WORKSPACE = "/workspace"
START_TRIES = 50
START_WAIT = 0.1
TIMEOUT_RE = re.compile(r"(\d{1,5})s?")
SOURCE_TOO_BIG = "The source archive is larger than this machine takes for a build."
BAD_SOURCE = (
    "The source archive is not a plain tar of files and folders, so the build cannot start."
)
NO_WORDS = (
    "A step with a dir needs an entrypoint or args, so there is no command to run in that folder."
)
BAD_DIR = (
    "A step's dir is a folder inside the workspace, given without a leading slash or a parent "
    "folder."
)
BAD_VARIABLE = "A step variable must be KEY=VALUE."
SOURCE_MISSING = "The source archive is gone, so the build cannot start."
TOO_MANY_ENTRIES = "The source has more top-level files and folders than this machine takes."


@dataclass
class _Log:
    """The build's log, cut to the limit. Past the limit it stops growing, and says so once."""

    limit: int
    text: str = ""
    truncated: bool = False

    def add(self, line: str) -> None:
        if self.truncated:
            return
        piece = line if line.endswith("\n") else line + "\n"
        if len(self.text) + len(piece) > self.limit:
            self.text += "[The log is cut here: it reached the limit of this machine.]\n"
            self.truncated = True
            return
        self.text += piece


@dataclass(frozen=True)
class _Job:
    """What the runner needs from the row, read once so no session stays open during the steps."""

    project: str
    location: str
    build_id: str
    token: str
    steps: list[dict[str, Any]]
    timeout: str
    data: bytes | None = field(default=None, repr=False)


def _seconds(text: str) -> int:
    """A Cloud Build timeout such as 600s. Anything else is the default."""
    found = TIMEOUT_RE.fullmatch(text or "")
    return int(found.group(1)) if found else DEFAULT_SECONDS


def _gunzip(data: bytes, cap: int) -> bytes:
    """A source archive is a gzipped tar, as `gcloud builds submit` sends it. Only the size cap
    limits the output."""
    if data[:2] != b"\x1f\x8b":
        if len(data) > cap:
            raise ContainerError(SOURCE_TOO_BIG)
        return data
    inflater = zlib.decompressobj(16 + zlib.MAX_WBITS)
    out = inflater.decompress(data, cap + 1)
    if len(out) > cap or inflater.unconsumed_tail:
        raise ContainerError(SOURCE_TOO_BIG)
    return out


def _member_parts(name: str) -> tuple[str, ...]:
    """The folders and the file of one archive member. An absolute name, a parent folder or a NUL is
    refused."""
    if name.startswith("/") or "\x00" in name:
        raise ContainerError(BAD_SOURCE)
    parts = tuple(p for p in name.split("/") if p not in ("", "."))
    if ".." in parts:
        raise ContainerError(BAD_SOURCE)
    return parts


def _extract(tar_bytes: bytes, dest: Path, cap: int) -> None:
    """Writes the members of an uncompressed tar into `dest`. Only files and folders are taken:
    links and devices are refused.

    Every member is checked before the first file is written, and a file is never written over an
    existing one.
    """
    total = 0
    try:
        with tarfile.open(fileobj=io.BytesIO(tar_bytes), mode="r:") as tar:
            plan: list[tuple[tuple[str, ...], tarfile.TarInfo | None]] = []
            for member in tar.getmembers():
                parts = _member_parts(member.name)
                if member.isdir():
                    plan.append((parts, None))
                    continue
                if not member.isreg():
                    raise ContainerError(BAD_SOURCE)
                total += member.size
                if total > cap:
                    raise ContainerError(SOURCE_TOO_BIG)
                plan.append((parts, member))
            for parts, member in plan:
                target = dest.joinpath(*parts)
                if member is None:
                    target.mkdir(parents=True, exist_ok=True)
                    continue
                target.parent.mkdir(parents=True, exist_ok=True)
                source = tar.extractfile(member)
                assert source is not None  # a regular member always has its data
                fd = os.open(target, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o644)
                with source, os.fdopen(fd, "wb") as out:
                    shutil.copyfileobj(source, out)
    except (tarfile.TarError, OSError):
        raise ContainerError(BAD_SOURCE) from None


def _unpack_tree(settings: ContainerSettings, build_id: str, data: bytes, cap: int) -> None:
    """Writes the source into the files folder, as `builds/<id>/src`. The folder must be new."""
    dest = copying.host_dest(f"builds/{build_id}/src", settings)
    dest.mkdir(parents=True)
    _extract(_gunzip(data, cap), dest, cap)


def step_argv(step: dict[str, Any]) -> tuple[str, ...]:
    """The command of a step. The entrypoint, when set, comes first, then the args. A dir runs the
    words inside it."""
    words = [step["entrypoint"]] if step.get("entrypoint") else []
    words += list(step.get("args") or [])
    folder = str(step.get("dir") or "")
    if folder and not words:
        raise ContainerError(NO_WORDS)
    if folder:
        # The folder is a path inside the workspace only: an absolute one or a parent folder is
        # refused.
        if folder.startswith("/") or ".." in folder.split("/") or "\x00" in folder:
            raise ContainerError(BAD_DIR)
        return ("sh", "-c", 'cd "$0" && exec "$@"', f"{WORKSPACE}/{folder}", *words)
    return tuple(words)


def step_env(build_id: str, project: str, location: str, step: dict[str, Any]) -> dict[str, str]:
    """The variables of a step: the build's own, as Cloud Build sets them, then the step's KEY=VALUE
    pairs."""
    env = {"BUILD_ID": build_id, "PROJECT_ID": project, "LOCATION": location}
    for item in step.get("env") or []:
        key, sep, value = str(item).partition("=")
        if not sep:
            raise ContainerError(BAD_VARIABLE)
        env[key] = value
    return env


class GoogleRunner:
    """Starts builds in the background and keeps each build's row up to date."""

    def __init__(
        self,
        sessions: async_sessionmaker[AsyncSession],
        driver: ContainerDriver,
        settings: GoogleFunctionsSettings,
        *,
        clock: Callable[[], float] = time.time,
        sleep: Sleep = asyncio.sleep,
    ) -> None:
        self._sessions = sessions
        self._driver = driver
        self._settings = settings
        self._clock = clock
        self._sleep = sleep
        self._tasks: set[asyncio.Task[None]] = set()

    def start(self, build_id: str) -> None:
        task = asyncio.create_task(self.run(build_id))
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    async def aclose(self) -> None:
        """Cancels the builds still running. Their volumes and folders are removed by the server's
        stop."""
        for task in list(self._tasks):
            task.cancel()
        await asyncio.gather(*self._tasks, return_exceptions=True)

    async def run(self, build_id: str) -> None:
        try:
            await self._run(build_id)
        except asyncio.CancelledError:
            raise
        except Exception as error:
            # Only the type is logged: an error can quote the build's text. The build must not stay
            # WORKING.
            log.error("cloud build stopped on a fault: %s", type(error).__name__)
            try:
                await self._finish(build_id, "INTERNAL_ERROR", "The build stopped on a fault.")
            except Exception:
                log.error("the fault of a cloud build could not be recorded")

    async def _run(self, build_id: str) -> None:
        job = await self._load(build_id)
        if job is None:
            return
        run = _Log(limit=self._settings.google_functions_max_log_kb * 1024)
        if not job.steps:
            await self._finish(build_id, "FAILURE", "The build has no steps.", run)
            return
        root, volume = "", "cb-" + uuid.uuid4().hex[:12]
        status, message = "SUCCESS", ""
        try:
            root = str(copying.root_dir(self._driver.settings))
            status, message = await self._prepare(job, root, volume, run)
            if status == "SUCCESS":
                deadline = self._clock() + min(
                    _seconds(job.timeout), self._settings.google_functions_build_minutes * 60
                )
                status, message = await self._steps(job, volume, deadline, run)
        except ContainerError as error:
            run.add(error.message)
            status, message = "FAILURE", error.message
        finally:
            await self._cleanup(job, root, volume)
        await self._finish(build_id, status, message, run)

    async def _load(self, build_id: str) -> _Job | None:
        """Marks the build as WORKING and reads its steps and its source. The start's transaction
        may still be open, so it is looked for a while."""
        for _ in range(START_TRIES):
            async with self._sessions.begin() as session:
                row = await _row(session, build_id, lock=True)
                if row is not None:
                    return await self._mark(session, row)
            await self._sleep(START_WAIT)
        return None

    async def _mark(self, session: AsyncSession, row: GoogleBuild) -> _Job | None:
        if row.status != "QUEUED":
            return None
        row.status = "WORKING"
        row.start_time = datetime.fromtimestamp(self._clock(), tz=UTC)
        body = dict(row.body)
        token = str(body.get("source", {}).get("storageSource", {}).get("object", ""))
        upload = await store.upload_row(session, x.token_of(token)) if token else None
        await session.flush()
        return _Job(
            project=row.project,
            location=row.location,
            build_id=row.build_id,
            token=token,
            steps=list(body.get("steps") or []),
            timeout=str(body.get("timeout", "600s")),
            data=upload.data if upload is not None else None,
        )

    async def _prepare(self, job: _Job, root: str, volume: str, run: _Log) -> tuple[str, str]:
        """Unpacks the source and copies its top-level entries into a volume that the steps
        mount."""
        if job.data is None:
            return "FAILURE", SOURCE_MISSING
        cap = self._driver.settings.container_max_copy_mb * 1024 * 1024
        await asyncio.to_thread(_unpack_tree, self._driver.settings, job.build_id, job.data, cap)
        entries = sorted(os.listdir(os.path.join(root, "builds", job.build_id, "src")))
        if len(entries) > TOP_ENTRIES_MAX:
            return "FAILURE", TOO_MANY_ENTRIES
        await self._driver.volume_create(volume, BOX_DISK_MB)
        image = str(job.steps[0]["name"])
        for entry in entries:
            await self._driver.volume_copy_in(
                volume, f"builds/{job.build_id}/src/{entry}", entry, image
            )
        run.add(f"Source: {len(entries)} top-level files and folders copied in.")
        return "SUCCESS", ""

    async def _steps(self, job: _Job, volume: str, deadline: float, run: _Log) -> tuple[str, str]:
        """Runs the steps in order. The first step that fails, times out or is cancelled ends the
        build."""
        for index, step in enumerate(job.steps, start=1):
            if await self._cancel_asked(job.build_id):
                return "CANCELLED", "The build was cancelled."
            remaining = int(deadline - self._clock())
            if remaining <= 0:
                return "TIMEOUT", "The build ran past its time limit."
            run.add(f"Step #{index}: {step['name']}")
            result = await self._driver.run_job(
                self._spec(job, index, step, volume),
                timeout_s=max(1, min(remaining, MAX_STEP_SECONDS)),
            )
            run.add(result.output)
            if result.timed_out:
                run.add(f"Step #{index} ran past its time limit and was stopped.")
                return "TIMEOUT", "A build step ran past the time limit."
            if result.exit_code != 0:
                run.add(f"Step #{index} exited with code {result.exit_code}.")
                return "FAILURE", f"Build step {index} failed."
            await self._save_log(job.build_id, run)
        return "SUCCESS", ""

    def _spec(self, job: _Job, index: int, step: dict[str, Any], volume: str) -> ContainerSpec:
        name = (
            "cb-"
            + hashlib.sha256(job.build_id.encode("utf-8")).hexdigest()[:12]
            + f"-{index}-"
            + uuid.uuid4().hex[:8]
        )
        return ContainerSpec(
            name=name,
            image=str(step["name"]),
            memory_mb=self._settings.google_functions_build_memory_mb,
            cpus=BOX_CPUS,
            pids=BOX_PIDS,
            disk_mb=BOX_DISK_MB,
            command=step_argv(step),
            env=step_env(job.build_id, job.project, job.location, step),
            mounts={volume: WORKSPACE},
        )

    async def _cleanup(self, job: _Job, root: str, volume: str) -> None:
        """Removes the volume and the unpacked folder. Each removal is tried on its own, so one
        failure keeps the other."""
        try:
            await self._driver.volume_remove(volume)
        except ContainerError:
            pass
        if root:
            await asyncio.to_thread(shutil.rmtree, os.path.join(root, "builds", job.build_id), True)

    async def _cancel_asked(self, build_id: str) -> bool:
        async with self._sessions.begin() as session:
            row = await _row(session, build_id)
            return bool(row is not None and row.cancel_requested)

    async def _save_log(self, build_id: str, run: _Log) -> None:
        async with self._sessions.begin() as session:
            row = await _row(session, build_id)
            if row is not None:
                row.logs = run.text

    async def _finish(
        self, build_id: str, status: str, message: str, run: _Log | None = None
    ) -> None:
        """Ends the build. A fault passes no log, so the log kept so far is not overwritten."""
        async with self._sessions.begin() as session:
            row = await _row(session, build_id, lock=True)
            if row is None or row.status in builds.TERMINAL:
                return
            if run is not None:
                row.logs = run.text
            await builds.finish(
                session, row, status, datetime.fromtimestamp(self._clock(), tz=UTC), message
            )
            await session.flush()


async def _row(session: AsyncSession, build_id: str, *, lock: bool = False) -> GoogleBuild | None:
    query = select(GoogleBuild).where(GoogleBuild.build_id == build_id)
    if lock:
        query = query.with_for_update()
    return (await session.execute(query)).scalar_one_or_none()
