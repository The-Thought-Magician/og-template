"""Runs an Azure Pipelines build in one container: its steps run in order, each as `sh` in that
container.

The container starts with one command that keeps it alive, and each step is then run in it with
`execute`,
so the container keeps the build's files between steps. The script is the definition's own text, run
by a
shell: that is the purpose of a build. Variables reach the steps as environment variables, and a
`$(Name)`
macro in a script is read as the variable of that name, so no value is ever written into the shell
line.
"""

from __future__ import annotations

import asyncio
import hashlib
import logging
import re
import time
import uuid
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.cloud.call import Refused
from app.cloud.compute.settings_azure_pipelines import AzurePipelinesSettings
from app.cloud.compute.tables_azure_pipelines import AzurePipelineBuild, AzurePipelineLog
from app.cloud.containers import ContainerDriver, ContainerError, ContainerSpec

log = logging.getLogger("app.cloud")
Sleep = Callable[[float], Awaitable[object]]
BOX_COMMAND = ("sleep", "86400")
BOX_CPUS = 1.0
BOX_PIDS = 256
BOX_DISK_MB = 2048
# A step runs as one exec in the box, and the driver's exec takes 600 seconds at most.
MAX_STEP_SECONDS = 600
START_TRIES = 50
START_WAIT = 0.1
ENV_NAME = re.compile(r"[A-Za-z_][A-Za-z0-9_]{0,127}")
MACRO = re.compile(r"\$\(([A-Za-z_][A-Za-z0-9_.]{0,127})\)")
OFF = (
    "Builds need the container service, which is not started on this server: set "
    "CLOUD_RUN_CONTAINERS=true."
)
CUT = "[The log is cut here: it reached the limit of this machine.]"
CANCELLED = "The build was cancelled before this step."
TIMED_OUT = "The step ran past its time limit and was stopped."
BAD_FOLDER = "A step's working folder holds a character that cannot be used in a path."
_runner: AzureRunner | None = None


def use_runner(runner: AzureRunner | None) -> None:
    """Set once by the server at start. None turns builds off."""
    global _runner
    _runner = runner


def start(build_id: int) -> None:
    """Hands a queued build to the runner. With no runner the queue call is refused, and its row is
    not kept."""
    if _runner is None:
        raise Refused("FAILED_PRECONDITION", OFF, 400)
    _runner.start(build_id)


def env_name(name: str) -> str:
    """A variable name as a container variable: letters, digits and underscores, dots become
    underscores, upper case."""
    return name.replace(".", "_").upper()


def environment(
    build_id: int, number: str, project: str, definition: str, variables: dict[str, Any]
) -> dict[str, str]:
    """The predefined variables, then the definition's own. A later name with the same container
    name wins."""
    env = {
        "BUILD_BUILDID": str(build_id),
        "BUILD_BUILDNUMBER": number,
        "SYSTEM_TEAMPROJECT": project,
        "BUILD_DEFINITIONNAME": definition,
    }
    for name, item in variables.items():
        value = item.get("value") if isinstance(item, dict) else item
        env[env_name(name)] = "" if value is None else str(value)
    return {key: value for key, value in env.items() if ENV_NAME.fullmatch(key)}


def expand(script: str, env: dict[str, str]) -> str:
    """Turns `$(Name)` into `${NAME}` when the name is a variable here. Other text is left as it
    is."""

    def swap(found: re.Match[str]) -> str:
        key = env_name(found.group(1))
        return "${" + key + "}" if key in env else found.group(0)

    return MACRO.sub(swap, script)


def step_command(script: str, folder: str) -> tuple[str, ...]:
    """The words run in the container. The script goes in as one word, so it is never parsed with
    the folder."""
    # The folder is a path inside the box only, which has no host folder, so only a NUL is refused
    # here.
    if "\x00" in folder:
        raise ContainerError(BAD_FOLDER)
    if folder:
        return ("sh", "-c", 'cd "$0" && sh -c "$1"', folder, script)
    return ("sh", "-c", script)


def _cut(text: str, budget: int) -> str:
    """The text, cut to the bytes that are left in the build's log budget."""
    raw = text.encode("utf-8")
    if len(raw) <= budget:
        return text
    return raw[: max(budget, 0)].decode("utf-8", "ignore") + "\n" + CUT + "\n"


@dataclass
class _Budget:
    """The bytes of log a build may keep, across all its steps. The first text past the limit is
    cut, and the cut is written once: the text after it is dropped."""

    left: int
    cut: bool = False

    def take(self, text: str) -> str:
        if self.cut:
            return ""
        if len(text.encode("utf-8")) > self.left:
            self.cut = True
        out = _cut(text, self.left)
        self.left = max(self.left - len(out.encode("utf-8")), 0)
        return out


class AzureRunner:
    """Starts builds in the background and keeps each build's row, timeline and logs up to date."""

    def __init__(
        self,
        sessions: async_sessionmaker[AsyncSession],
        driver: ContainerDriver,
        settings: AzurePipelinesSettings,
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

    def start(self, build_id: int) -> None:
        task = asyncio.create_task(self.run(build_id))
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    async def aclose(self) -> None:
        for task in list(self._tasks):
            task.cancel()
        await asyncio.gather(*self._tasks, return_exceptions=True)

    async def run(self, build_id: int) -> None:
        try:
            await self._run(build_id)
        except asyncio.CancelledError:
            raise
        except Exception as error:
            # Only the type: an error can quote a script or a variable. The build must not stay in
            # progress.
            log.error("azure build stopped on a fault: %s", type(error).__name__)
            try:
                await self._finish(build_id, "failed", [], None)
            except Exception:
                log.error("the fault of an azure build could not be recorded")

    async def _run(self, build_id: int) -> None:
        job = await self._load(build_id)
        if job is None:
            return
        timeline: list[dict[str, Any]] = []
        job_id = str(uuid.uuid4())
        budget = _Budget(left=self._settings.azure_pipelines_max_log_kb * 1024)
        box: str | None = None
        result = "succeeded"
        try:
            started = await self._driver.run(self._spec(job))
            box = started.id
            result = await self._steps(build_id, job, box, budget, timeline, job_id)
        except ContainerError as error:
            await self._log(build_id, 1, budget.take(error.message + "\n"))
            result = "failed"
        finally:
            if box is not None:
                await self._remove(box)
        await self._finish(build_id, result, timeline, job_id)

    async def _load(self, build_id: int) -> dict[str, Any] | None:
        """Reads what the build runs with, and marks it in progress. The queue's transaction may
        still be open, so the row is looked for a while."""
        for _ in range(START_TRIES):
            async with self._sessions.begin() as session:
                row = await session.get(AzurePipelineBuild, build_id, with_for_update=True)
                if row is not None:
                    return self._mark(row)
            await self._sleep(START_WAIT)
        return None

    def _mark(self, row: AzurePipelineBuild) -> dict[str, Any] | None:
        if row.status != "notStarted":
            return None
        now = datetime.fromtimestamp(self._clock(), tz=UTC)
        if row.cancel_requested:
            row.status, row.result, row.started_at, row.finished_at = (
                "completed",
                "canceled",
                now,
                now,
            )
            return None
        row.status, row.started_at = "inProgress", now
        return {
            "id": row.id,
            "number": row.number,
            "project": row.project,
            "definition": str(row.body.get("definition", {}).get("name", "")),
            "steps": list(row.body.get("process", {}).get("phases", [{}])[0].get("steps", [])),
            "variables": dict(row.body.get("variables", {})),
            "timeout": int(
                row.body.get("jobTimeoutInMinutes", self._settings.azure_pipelines_max_minutes)
            ),
        }

    def _spec(self, job: dict[str, Any]) -> ContainerSpec:
        name = (
            "az-"
            + hashlib.sha256(str(job["id"]).encode("utf-8")).hexdigest()[:12]
            + "-"
            + uuid.uuid4().hex[:8]
        )
        return ContainerSpec(
            name=name,
            image=self._settings.azure_pipelines_image,
            memory_mb=self._settings.azure_pipelines_memory_mb,
            cpus=BOX_CPUS,
            pids=BOX_PIDS,
            disk_mb=BOX_DISK_MB,
            command=BOX_COMMAND,
            env=environment(
                job["id"], job["number"], job["project"], job["definition"], job["variables"]
            ),
        )

    async def _steps(
        self,
        build_id: int,
        job: dict[str, Any],
        box: str,
        budget: _Budget,
        timeline: list[dict[str, Any]],
        job_id: str,
    ) -> str:
        """Runs the steps in order. A failed step ends the build unless its condition or its
        continue-on-error says otherwise."""
        env = environment(
            job["id"], job["number"], job["project"], job["definition"], job["variables"]
        )
        deadline = self._clock() + job["timeout"] * 60
        ok, cancelled = True, False
        for index, step in enumerate(job["steps"], start=1):
            started = datetime.fromtimestamp(self._clock(), tz=UTC)
            cancelled = cancelled or await self._cancel_asked(build_id)
            result, text = await self._one(step, box, env, ok, deadline, cancelled)
            if result == "failed" and not step.get("continueOnError"):
                ok = False
            await self._log(build_id, index, budget.take(text))
            timeline.append(
                _record(
                    job_id,
                    index,
                    step,
                    result,
                    started,
                    datetime.fromtimestamp(self._clock(), tz=UTC),
                )
            )
            await self._save_timeline(build_id, timeline)
        if cancelled:
            return "canceled"
        return "succeeded" if ok else "failed"

    async def _one(
        self,
        step: dict[str, Any],
        box: str,
        env: dict[str, str],
        ok: bool,
        deadline: float,
        cancelled: bool,
    ) -> tuple[str, str]:
        """One step: its result, and the text of its log. A step the condition or the flag skips has
        an empty log."""
        condition = step.get("condition", "succeeded()")
        if not step.get("enabled", True):
            return "skipped", ""
        if cancelled:
            return "canceled", CANCELLED + "\n"
        if (condition == "succeeded()" and not ok) or (condition == "failed()" and ok):
            return "skipped", ""
        remaining = int(deadline - self._clock())
        if remaining <= 0:
            return "failed", TIMED_OUT + "\n"
        inputs = step.get("inputs", {})
        minutes = int(step.get("timeoutInMinutes") or 0)
        limit = min(remaining, MAX_STEP_SECONDS, minutes * 60 if minutes else remaining)
        script = expand(str(inputs.get("script", "")), env)
        command = step_command(script, str(inputs.get("workingDirectory", "")))
        header = f"$ {step.get('displayName', 'Step')}\n"
        try:
            outcome = await self._driver.execute(box, list(command), timeout_s=max(1, limit))
        except ContainerError as error:
            return "failed", header + error.message + "\n"
        text = header + outcome.output + f"\nThe step exited with code {outcome.exit_code}.\n"
        return ("succeeded" if outcome.exit_code == 0 else "failed"), text

    async def _cancel_asked(self, build_id: int) -> bool:
        async with self._sessions.begin() as session:
            row = await session.get(AzurePipelineBuild, build_id)
            return bool(row is not None and row.cancel_requested)

    async def _log(self, build_id: int, log_id: int, text: str) -> None:
        """Keeps one step's log. A build has one row per step, so a later save of the same step adds
        its text to the end."""
        async with self._sessions.begin() as session:
            found = (
                await session.execute(
                    select(AzurePipelineLog).where(
                        AzurePipelineLog.build_id == build_id, AzurePipelineLog.log_id == log_id
                    )
                )
            ).scalar_one_or_none()
            if found is None:
                session.add(
                    AzurePipelineLog(
                        build_id=build_id, log_id=log_id, content=text, line_count=text.count("\n")
                    )
                )
            else:
                found.content = found.content + text
                found.line_count = found.content.count("\n")

    async def _save_timeline(self, build_id: int, timeline: list[dict[str, Any]]) -> None:
        async with self._sessions.begin() as session:
            row = await session.get(AzurePipelineBuild, build_id)
            if row is not None:
                row.timeline = list(timeline)

    async def _finish(
        self, build_id: int, result: str, timeline: list[dict[str, Any]], job_id: str | None
    ) -> None:
        async with self._sessions.begin() as session:
            row = await session.get(AzurePipelineBuild, build_id)
            if row is None or row.status == "completed":
                return
            now = datetime.fromtimestamp(self._clock(), tz=UTC)
            if job_id is not None:
                timeline.insert(0, _job_record(job_id, result, row.started_at or now, now))
            row.timeline = list(timeline)
            row.result = result
            row.status = "completed"
            row.finished_at = now

    async def _remove(self, box: str) -> None:
        for step in (lambda: self._driver.stop(box, 2), lambda: self._driver.remove(box)):
            try:
                await step()
            except ContainerError:
                pass


def _record(
    job_id: str,
    index: int,
    step: dict[str, Any],
    result: str,
    started: datetime,
    finished: datetime,
) -> dict[str, Any]:
    return {
        "id": str(uuid.uuid4()),
        "parentId": job_id,
        "type": "Task",
        "name": str(step.get("displayName", "Step")),
        "state": "completed",
        "result": result,
        "order": index,
        "startTime": started.isoformat(),
        "finishTime": finished.isoformat(),
        "log": {"id": index, "type": "Container"},
    }


def _job_record(job_id: str, result: str, started: datetime, finished: datetime) -> dict[str, Any]:
    return {
        "id": job_id,
        "parentId": None,
        "type": "Job",
        "name": "Agent job",
        "state": "completed",
        "result": result,
        "order": 0,
        "startTime": started.isoformat(),
        "finishTime": finished.isoformat(),
    }
