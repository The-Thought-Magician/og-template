"""Runs the steps of an Azure Container Registry run on the build runner's box, one run at a time
per box.

The box is the runner's own container from azure_pipelines_run.py: it starts with one command that
keeps it alive, and
each step is a shell line run in it with `execute`, in order. A failed step ends the run. The log of
the run is kept
in its row, step by step, and a cancel is read between two steps. The server sets the runner
(`compute/running.py`) only
when the container service is on, so with none a run is refused before it is queued.
"""

import asyncio
import hashlib
import logging
import time
import uuid
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.cloud.compute.azure_pipelines_run import (
    BOX_COMMAND,
    BOX_CPUS,
    BOX_DISK_MB,
    BOX_PIDS,
    env_name,
    step_command,
)
from app.cloud.compute.settings_azure_registry import AzureRegistrySettings
from app.cloud.compute.tables_azure_registry_runs import CloudAcrRun, CloudAcrRunLog
from app.cloud.containers import ContainerDriver, ContainerError, ContainerSpec
from app.cloud.containers.errors import ContainerTimeout

log = logging.getLogger("app.cloud")
Sleep = Callable[[float], Awaitable[object]]
START_TRIES = 50
START_WAIT = 0.1
MAX_STEP_SECONDS = 3600
FINISHED = frozenset({"Succeeded", "Failed", "Canceled", "Timeout", "Error"})
CANCELLED = "The run was canceled before this step."
TIMED_OUT = "The run ran past its time limit and was stopped."
TIMED_OUT_STEP = "This step ran past the time limit of the run and was stopped."
CUT = "[The log is cut here: it reached the limit of this machine.]"
OFF = (
    "Runs need the container service, which is not started on this server: set "
    "CLOUD_RUN_CONTAINERS=true."
)
_runner: "RunRunner | None" = None


def use_runner(runner: "RunRunner | None") -> None:
    """Set once by the server at start, and only with the container service on. None turns runs
    off."""
    global _runner
    _runner = runner


def current_runner() -> "RunRunner | None":
    return _runner


class _Budget:
    """The bytes of log one run may keep. The first text past the limit is cut, and the cut is
    written once."""

    def __init__(self, left: int) -> None:
        self.left = left
        self.cut = False

    def take(self, text: str) -> str:
        if self.cut:
            return ""
        raw = text.encode("utf-8")
        if len(raw) <= self.left:
            self.left -= len(raw)
            return text
        self.cut = True
        kept = raw[: max(self.left, 0)].decode("utf-8", "ignore")
        self.left = 0
        return kept + "\n" + CUT + "\n"


def environment(values: dict[str, str]) -> dict[str, str]:
    """The run's values as variables of its box. A later name with the same box name wins."""
    return {env_name(name): value for name, value in values.items()}


class RunRunner:
    """Starts runs in the background and keeps each run's status, error and log up to date."""

    def __init__(
        self,
        sessions: async_sessionmaker[AsyncSession],
        driver: ContainerDriver,
        settings: AzureRegistrySettings,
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

    def start(self, run_pk: int) -> None:
        task = asyncio.create_task(self.run(run_pk))
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    async def aclose(self) -> None:
        for task in list(self._tasks):
            task.cancel()
        await asyncio.gather(*self._tasks, return_exceptions=True)

    async def run(self, run_pk: int) -> None:
        try:
            await self._run(run_pk)
        except asyncio.CancelledError:
            raise
        except Exception as error:
            # Only the type is logged: an error can quote a step or a value. The run must not stay
            # in progress.
            log.error("azure registry run stopped on a fault: %s", type(error).__name__)
            try:
                await self._finish(run_pk, "Error", "The run stopped on a fault on this machine.")
            except Exception:
                log.error("the fault of an azure registry run could not be recorded")

    async def _run(self, run_pk: int) -> None:
        job = await self._load(run_pk)
        if job is None:
            return
        budget = _Budget(self._settings.cloud_azure_registry_run_log_kb * 1024)
        box: str | None = None
        result, message = "Succeeded", ""
        try:
            started = await self._driver.run(self._spec(job))
            box = started.id
            result = await self._steps(run_pk, job, box, budget)
        except ContainerError as error:
            await self._append(run_pk, budget.take(error.message + "\n"))
            result = "Failed"
        finally:
            if box is not None:
                await self._remove(box)
        if result == "Failed":
            message = "A step of the run failed."
        await self._finish(run_pk, result, message)

    async def _load(self, run_pk: int) -> dict[str, Any] | None:
        """Reads what the run does and marks it started. The queue's transaction may still be open,
        so the row is looked for a while."""
        for _ in range(START_TRIES):
            async with self._sessions.begin() as session:
                row = await session.get(CloudAcrRun, run_pk, with_for_update=True)
                if row is not None:
                    return self._mark(row)
            await self._sleep(START_WAIT)
        return None

    def _mark(self, row: CloudAcrRun) -> dict[str, Any] | None:
        if row.status != "Queued":
            return None
        now = datetime.fromtimestamp(self._clock(), tz=UTC)
        if row.cancel_requested:
            row.status, row.finished_at = "Canceled", now
            return None
        row.status, row.started_at = "Started", now
        body = dict(row.body)
        return {
            "id": row.id,
            "steps": list(body.get("steps", [])),
            "values": dict(body.get("values", {})),
            "timeout": int(row.timeout_s),
        }

    def _spec(self, job: dict[str, Any]) -> ContainerSpec:
        name = (
            "acr-"
            + hashlib.sha256(str(job["id"]).encode("utf-8")).hexdigest()[:12]
            + "-"
            + uuid.uuid4().hex[:8]
        )
        return ContainerSpec(
            name=name,
            image=self._settings.cloud_azure_registry_run_image,
            memory_mb=self._settings.cloud_azure_registry_run_memory_mb,
            cpus=BOX_CPUS,
            pids=BOX_PIDS,
            disk_mb=BOX_DISK_MB,
            command=BOX_COMMAND,
            env=environment(job["values"]),
        )

    async def _steps(self, run_pk: int, job: dict[str, Any], box: str, budget: _Budget) -> str:
        """Runs the steps in order. A cancel or the time limit ends the run at the next step; a
        failed step ends it at once."""
        deadline = self._clock() + job["timeout"]
        total = len(job["steps"])
        for index, command in enumerate(job["steps"], start=1):
            if await self._cancel_asked(run_pk):
                await self._append(run_pk, budget.take(CANCELLED + "\n"))
                return "Canceled"
            remaining = int(deadline - self._clock())
            if remaining <= 0:
                await self._append(run_pk, budget.take(TIMED_OUT + "\n"))
                return "Timeout"
            if index == 1:
                await self._set_status(run_pk, "Running")
            header = f"Step {index}/{total}: {command}\n"
            try:
                outcome = await self._driver.execute(
                    box,
                    list(step_command(command, "")),
                    timeout_s=max(1, min(remaining, MAX_STEP_SECONDS)),
                )
            except ContainerTimeout:
                await self._append(run_pk, budget.take(header + TIMED_OUT_STEP + "\n"))
                return "Timeout"
            except ContainerError as error:
                await self._append(run_pk, budget.take(header + error.message + "\n"))
                return "Failed"
            await self._append(
                run_pk,
                budget.take(
                    header
                    + outcome.output
                    + f"\nStep {index} exited with code {outcome.exit_code}.\n"
                ),
            )
            if outcome.exit_code != 0:
                return "Failed"
        return "Succeeded"

    async def _cancel_asked(self, run_pk: int) -> bool:
        async with self._sessions.begin() as session:
            row = await session.get(CloudAcrRun, run_pk)
            return bool(row is not None and row.cancel_requested)

    async def _set_status(self, run_pk: int, status: str) -> None:
        async with self._sessions.begin() as session:
            row = await session.get(CloudAcrRun, run_pk)
            if row is not None and row.status not in FINISHED:
                row.status = status

    async def _append(self, run_pk: int, text: str) -> None:
        """Adds one step's text to the run's log, which is kept in the row of the run."""
        if not text:
            return
        async with self._sessions.begin() as session:
            found = await session.get(CloudAcrRunLog, run_pk)
            if found is None:
                session.add(
                    CloudAcrRunLog(run_pk=run_pk, content=text, line_count=text.count("\n"))
                )
            else:
                found.content = found.content + text
                found.line_count = found.content.count("\n")

    async def _finish(self, run_pk: int, result: str, message: str) -> None:
        async with self._sessions.begin() as session:
            row = await session.get(CloudAcrRun, run_pk)
            if row is None or row.status in FINISHED:
                return
            row.status = result
            row.error_message = message
            row.finished_at = datetime.fromtimestamp(self._clock(), tz=UTC)

    async def _remove(self, box: str) -> None:
        for step in (lambda: self._driver.stop(box, 2), lambda: self._driver.remove(box)):
            try:
                await step()
            except ContainerError:
                pass
