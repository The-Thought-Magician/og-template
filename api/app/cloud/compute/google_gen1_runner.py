"""Runs the runs of 1st gen functions in containers: a deploy, a call, a Pub/Sub event or a webhook
request.

A deploy unpacks the function's source into a volume and copies it in with the runtime's image: it
does not run
the entry point, so a deploy that succeeds means the source and the image are both here. Every other
run does
the same, then runs the entry point (as the command, in the copied source) with the input in
FUNCTION_INPUT, and
its output is the result. The box has the limits of the build runner, see
google_functions_runner.py.

The runner reads each run's row after the call that made it ends, and it writes the status at the
end. A waiting
call is woken by `wait`; nothing else polls. See docs/cloud/compute-google.md.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import os
import shutil
import time
import uuid
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.cloud.compute import google_functions_runner as gr
from app.cloud.compute import google_functions_store as store
from app.cloud.compute import google_functions_values as x
from app.cloud.compute import google_gen1_runs as runs
from app.cloud.compute.google_functions_v1 import function_json
from app.cloud.compute.settings_google_functions import GoogleFunctionsSettings
from app.cloud.compute.tables_google_gen1 import GoogleGen1Function
from app.cloud.containers import ContainerDriver, ContainerError, ContainerSpec, copying

log = logging.getLogger("app.cloud")
Sleep = Callable[[float], Awaitable[object]]
MB = 1024 * 1024
# Google's status codes for a run that did not succeed, as the 2nd gen builds give them.
CODES = {"FAILURE": 13, "INTERNAL_ERROR": 13, "TIMEOUT": 4}
GONE = "The function is gone, so the run cannot start."
RUNTIME_GONE = "The runtime of this function is not on this server: see GOOGLE_FUNCTIONS_RUNTIMES."
SOURCE_MISSING = "The source archive is gone, so the run cannot start."
TOO_MANY = "The source has more top-level files and folders than this machine takes."
DEFAULT_MEMORY_MB = 256


@dataclass(frozen=True)
class _Box:
    """What a run needs, read once so that no transaction is open while the box runs."""

    run_id: str
    kind: str
    project: str
    location: str
    function_id: str
    data: str
    body: dict[str, Any] | None
    source: bytes | None


def _env_of(body: dict[str, Any]) -> dict[str, str]:
    return {str(k): str(val) for k, val in dict(body.get("environmentVariables") or {}).items()}


def _source_token(body: dict[str, Any]) -> str:
    return str(body.get("sourceUploadUrl", "")).rsplit("/", 1)[-1]


class Gen1Runner:
    """Starts runs in the background, keeps each run's row up to date, and wakes the calls that wait
    for them."""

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
        self._events: dict[str, asyncio.Event] = {}

    def start(self, run_id: str) -> None:
        task = asyncio.create_task(self.run(run_id))
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    async def aclose(self) -> None:
        """Cancels the runs still going. Their volumes and folders are removed by the server's
        stop."""
        for task in list(self._tasks):
            task.cancel()
        await asyncio.gather(*self._tasks, return_exceptions=True)

    async def wait(self, run_id: str, seconds: float) -> None:
        """Returns when the run has ended, or after `seconds`. The event is filed before the first
        look, so an end in between is not missed."""
        event = self._events.setdefault(run_id, asyncio.Event())
        try:
            if await self._ended(run_id):
                return
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(event.wait(), seconds)
        finally:
            self._events.pop(run_id, None)

    async def run(self, run_id: str) -> None:
        try:
            await self._run(run_id)
        except asyncio.CancelledError:
            raise
        except Exception as error:
            # Only the type is logged: an error can quote the run's input. The run must not stay
            # WORKING.
            log.error("1st gen run stopped on a fault: %s", type(error).__name__)
            try:
                await self._finish(run_id, "INTERNAL_ERROR", "", "The run stopped on a fault.")
            except Exception:
                log.error("the fault of a 1st gen run could not be recorded")

    async def _run(self, run_id: str) -> None:
        box = await self._load(run_id)
        if box is None:
            return
        root, volume = "", "g1-" + uuid.uuid4().hex[:12]
        status, result, message = "SUCCESS", "", ""
        try:
            root = str(copying.root_dir(self._driver.settings))
            status, result, message = await self._work(box, root, volume)
        except ContainerError as error:
            status, message = "FAILURE", error.message
        finally:
            await self._cleanup(box, root, volume)
        await self._finish(run_id, status, result, message)

    async def _load(self, run_id: str) -> _Box | None:
        """Marks the run WORKING and reads its function and source. The call's transaction may still
        be open, so it is looked for a while."""
        for _ in range(gr.START_TRIES):
            async with self._sessions.begin() as session:
                row = await runs.run_row(session, run_id, lock=True)
                if row is not None:
                    return await self._mark(session, row)
            await self._sleep(gr.START_WAIT)
        return None

    async def _mark(self, session: AsyncSession, row: Any) -> _Box | None:
        if row.status != runs.QUEUED:
            return None
        row.status = "WORKING"
        fn = await session.scalar(
            select(GoogleGen1Function).where(
                GoogleGen1Function.project == row.project,
                GoogleGen1Function.location == row.location,
                GoogleGen1Function.function_id == row.function_id,
            )
        )
        body = dict(fn.body) if fn is not None else None
        token = _source_token(body) if body is not None else ""
        upload = await store.upload_row(session, token) if token else None
        await session.flush()
        return _Box(
            run_id=row.run_id,
            kind=row.kind,
            project=row.project,
            location=row.location,
            function_id=row.function_id,
            data=row.data,
            body=body,
            source=upload.data if upload is not None else None,
        )

    async def _work(self, box: _Box, root: str, volume: str) -> tuple[str, str, str]:
        if box.body is None:
            return "FAILURE", "", GONE
        if box.source is None:
            return "FAILURE", "", SOURCE_MISSING
        image = self._settings.google_functions_runtimes.get(str(box.body.get("runtime", "")))
        if image is None:
            return "FAILURE", "", RUNTIME_GONE
        cap = self._driver.settings.container_max_copy_mb * MB
        await asyncio.to_thread(gr._unpack_tree, self._driver.settings, box.run_id, box.source, cap)
        entries = sorted(os.listdir(os.path.join(root, "builds", box.run_id, "src")))
        if len(entries) > gr.TOP_ENTRIES_MAX:
            return "FAILURE", "", TOO_MANY
        await self._driver.volume_create(volume, gr.BOX_DISK_MB)
        for entry in entries:
            await self._driver.volume_copy_in(
                volume, f"builds/{box.run_id}/src/{entry}", entry, image
            )
        if box.kind == "deploy":
            return "SUCCESS", "", ""
        return await self._call(box, image, volume)

    async def _call(self, box: _Box, image: str, volume: str) -> tuple[str, str, str]:
        body = box.body or {}
        timeout = min(gr._seconds(str(body.get("timeout", "60s"))), gr.MAX_STEP_SECONDS)
        env = {**_env_of(body), "FUNCTION_INPUT": box.data, "FUNCTION_KIND": box.kind}
        spec = ContainerSpec(
            name="g1-" + uuid.uuid4().hex[:16],
            image=image,
            memory_mb=int(body.get("availableMemoryMb", DEFAULT_MEMORY_MB)),
            cpus=gr.BOX_CPUS,
            pids=gr.BOX_PIDS,
            disk_mb=gr.BOX_DISK_MB,
            # The entry point is an argument, not shell text: it runs inside the source folder.
            command=(
                "sh",
                "-c",
                'cd "$0" && exec "$@"',
                gr.WORKSPACE,
                str(body.get("entryPoint", "")),
            ),
            env=env,
            mounts={volume: gr.WORKSPACE},
        )
        outcome = await self._driver.run_job(spec, timeout_s=max(1, timeout))
        output = outcome.output[: runs.RESULT_MAX]
        if outcome.timed_out:
            return "TIMEOUT", output, "The function ran past its time limit."
        if outcome.exit_code != 0:
            return "FAILURE", output, f"The function exited with code {outcome.exit_code}."
        return "SUCCESS", output, ""

    async def _cleanup(self, box: _Box, root: str, volume: str) -> None:
        """Removes the volume and the unpacked folder. A volume that was never made is not an
        error."""
        try:
            await self._driver.volume_remove(volume)
        except ContainerError:
            pass
        if root:
            await asyncio.to_thread(shutil.rmtree, os.path.join(root, "builds", box.run_id), True)

    async def _ended(self, run_id: str) -> bool:
        async with self._sessions.begin() as session:
            row = await runs.run_row(session, run_id)
        return row is None or row.status in runs.TERMINAL

    async def _finish(self, run_id: str, status: str, result: str, message: str) -> None:
        """Ends the run and, for a deploy, the function and its operation. A run that already ended
        is left as it is."""
        now = datetime.fromtimestamp(self._clock(), tz=UTC)
        try:
            async with self._sessions.begin() as session:
                row = await runs.run_row(session, run_id, lock=True)
                if row is not None and row.status not in runs.TERMINAL:
                    row.status = status
                    row.result = result[: runs.RESULT_MAX]
                    row.message = message
                    row.finish_time = now
                    if row.kind == "deploy":
                        await _settle_deploy(session, row, now)
                    await session.flush()
        finally:
            event = self._events.pop(run_id, None)
            if event is not None:
                event.set()


async def _settle_deploy(session: AsyncSession, row: Any, now: datetime) -> None:
    """The function is ACTIVE or FAILED, unless a newer deploy has started since, and its operation
    is done."""
    fn = await session.scalar(
        select(GoogleGen1Function).where(
            GoogleGen1Function.project == row.project,
            GoogleGen1Function.location == row.location,
            GoogleGen1Function.function_id == row.function_id,
        )
    )
    ok = row.status == "SUCCESS"
    if fn is not None and fn.run_id == row.run_id:
        fn.state = "ACTIVE" if ok else "FAILED"
        fn.update_time = now
    op = await store.operation_row(
        session, "functions1", x.operation_name(row.project, row.location, row.run_id)
    )
    if op is None:
        return
    op.done = True
    op.response = function_json(fn, row.project, row.location) if ok and fn is not None else None
    if not ok:
        op.error = {
            "code": CODES.get(row.status, 13),
            "message": row.message or "The deploy did not succeed.",
            "details": [],
        }
