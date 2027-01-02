"""Runs one build in the background: a box from the project's image, the buildspec's commands in
order, and the
result kept in the build record.

The commands run with `sh -c`, inside the box, with no rights beyond the box's limits. That is the
purpose of a
build, and it is the one place where a client's text is run as a script. Nothing else is built into
a shell line.
"""

from __future__ import annotations

import asyncio
import hashlib
import logging
import time
import uuid
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.cloud.call import Refused
from app.cloud.compute import amazon_functions_buildspec as buildspec
from app.cloud.compute.settings_compute import ComputeSettings
from app.cloud.compute.tables_compute import CloudBuild
from app.cloud.containers import ContainerDriver, ContainerError, ContainerSpec

log = logging.getLogger("app.cloud")
Sleep = Callable[[float], Awaitable[object]]
# Our own CPU share for each build size. These are this machine's numbers, not Amazon's.
CPUS = {"small": 1.0, "medium": 2.0, "large": 4.0}
BOX_DISK_MB = 2048
BOX_PIDS = 256
BOX_COMMAND = ("sleep", "86400")
# A command may run for up to the container service's own limit per call, so longer runs are split
# by phase.
MAX_COMMAND_SECONDS = 600
START_TRIES = 50
START_WAIT = 0.1
TOO_LONG = "took too long"


@dataclass
class _Run:
    """What one build has done so far: its phases, and its log, cut to the limit of the settings."""

    build_id: str
    limit: int
    clock: Callable[[], float]
    phases: list[dict[str, Any]] = field(default_factory=list)
    current: str = "SUBMITTED"
    text: str = ""
    truncated: bool = False

    def enter(self, name: str) -> None:
        self.current = name
        self.phases.append(
            {"phaseType": name, "phaseStatus": "IN_PROGRESS", "startTime": self.clock()}
        )

    def leave(self, status: str) -> None:
        last = self.phases[-1]
        last["phaseStatus"] = status
        last["endTime"] = self.clock()
        last["durationInSeconds"] = int(last["endTime"] - last["startTime"])

    def log(self, line: str) -> None:
        """Adds a line to the log. Past the limit the log stops growing, and says so once."""
        if self.truncated:
            return
        piece = line if line.endswith("\n") else line + "\n"
        if len(self.text) + len(piece) > self.limit:
            self.text += "[The log is cut here: it reached the limit of this machine.]\n"
            self.truncated = True
            return
        self.text += piece


class Executor:
    """Starts builds in the background and keeps each build's record up to date."""

    def __init__(
        self,
        sessions: async_sessionmaker[AsyncSession],
        driver: ContainerDriver,
        settings: ComputeSettings,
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
        """Cancels the builds that are still running. Their boxes are removed when the server
        stops."""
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
            # running.
            log.error("build stopped on a fault: %s", type(error).__name__)
            try:
                await self._finish_fault(build_id)
            except Exception:
                log.error("the fault of a build could not be recorded")

    async def _run(self, build_id: str) -> None:
        cfg = await self._config(build_id)
        plan = buildspec.parse(str(cfg.get("buildspec", "")))
        env = {**plan.variables, **dict(cfg.get("env", {}))}
        deadline = self._clock() + int(cfg.get("timeout_min", 60)) * 60
        run = _Run(
            build_id=build_id, limit=self._settings.builds_max_log_kb * 1024, clock=self._clock
        )
        run.enter("PROVISIONING")
        await self._save(run, None)
        try:
            if self._settings.builds_pull_images:
                await self._driver.image_pull(str(cfg["image"]))
            started = await self._driver.run(self._spec(build_id, cfg, env))
        except ContainerError as error:
            run.log(error.message)
            run.leave("FAULT")
            await self._end(run, "FAULT")
            return
        try:
            status = await self._phases(run, plan, started.id, deadline)
        finally:
            await self._remove(started.id)
        await self._end(run, status)

    async def _phases(self, run: _Run, plan: buildspec.Plan, ref: str, deadline: float) -> str:
        """Runs each phase's commands in order. The first command that fails ends the build, as its
        status says."""
        for name, commands in plan.phases:
            run.enter(name.upper())
            await self._save(run, None)
            status = "SUCCEEDED"
            for command in commands:
                if await self._stop_asked(run.build_id):
                    status = "STOPPED"
                    break
                remaining = deadline - self._clock()
                if remaining <= 0:
                    status = "TIMED_OUT"
                    break
                run.log(f"$ {command}")
                try:
                    result = await self._driver.execute(
                        ref,
                        ["sh", "-c", command],
                        timeout_s=max(1, min(MAX_COMMAND_SECONDS, int(remaining))),
                    )
                except ContainerError as error:
                    run.log(error.message)
                    status = "TIMED_OUT" if TOO_LONG in error.message else "FAULT"
                    break
                run.log(result.output)
                if result.exit_code != 0:
                    run.log(f"The command exited with code {result.exit_code}.")
                    status = "FAILED"
                    break
            run.leave(status)
            await self._save(run, None)
            if status != "SUCCEEDED":
                return status
        return "SUCCEEDED"

    async def _end(self, run: _Run, status: str) -> None:
        run.enter("COMPLETED")
        run.leave(status)
        await self._save(run, status)

    def _spec(self, build_id: str, cfg: dict[str, Any], env: dict[str, str]) -> ContainerSpec:
        size = str(cfg.get("size", "small"))
        memory = {
            "small": self._settings.builds_small_mb,
            "medium": self._settings.builds_medium_mb,
            "large": self._settings.builds_large_mb,
        }
        name = (
            "bld-"
            + hashlib.sha256(build_id.encode("utf-8")).hexdigest()[:12]
            + "-"
            + uuid.uuid4().hex[:8]
        )
        return ContainerSpec(
            name=name,
            image=str(cfg["image"]),
            memory_mb=memory.get(size, self._settings.builds_small_mb),
            cpus=CPUS.get(size, 1.0),
            pids=BOX_PIDS,
            disk_mb=BOX_DISK_MB,
            env=env,
            command=BOX_COMMAND,
        )

    async def _remove(self, ref: str) -> None:
        for step in (lambda: self._driver.stop(ref, 2), lambda: self._driver.remove(ref)):
            try:
                await step()
            except ContainerError:
                pass

    async def _config(self, build_id: str) -> dict[str, Any]:
        """The build's settings. The start's transaction may still be open, so the row is looked for
        a while."""
        for _ in range(START_TRIES):
            async with self._sessions.begin() as session:
                row = await _row(session, build_id)
                if row is not None:
                    return dict(row.config)
            await self._sleep(START_WAIT)
        raise Refused("ResourceNotFoundException", "Build does not exist.", 400)

    async def _stop_asked(self, build_id: str) -> bool:
        async with self._sessions.begin() as session:
            row = await _row(session, build_id)
            return bool(row is not None and row.stop_requested)

    async def _save(self, run: _Run, status: str | None) -> None:
        async with self._sessions.begin() as session:
            row = await _row(session, run.build_id)
            if row is None:
                return
            row.phases = list(run.phases)
            row.current_phase = run.current
            row.logs = run.text
            if status is not None:
                row.status = status
                row.ended_at = _when(self._clock())
            await session.flush()

    async def _finish_fault(self, build_id: str) -> None:
        async with self._sessions.begin() as session:
            row = await _row(session, build_id)
            if row is not None:
                row.status = "FAULT"
                row.ended_at = _when(self._clock())


async def _row(session: AsyncSession, build_id: str) -> CloudBuild | None:
    return (
        await session.execute(select(CloudBuild).where(CloudBuild.build_id == build_id))
    ).scalar_one_or_none()


def _when(epoch: float) -> datetime:
    return datetime.fromtimestamp(epoch, tz=UTC)


_executor: Executor | None = None


def set_executor(executor: Executor | None) -> None:
    """Set once by the server at start, with the box driver and the sessions. None turns builds
    off."""
    global _executor
    _executor = executor


def start_build(build_id: str) -> None:
    """Hands a build to the runner. With no runner the start is refused, before the build is kept as
    running."""
    if _executor is None:
        raise Refused(
            "InvalidInputException",
            "Builds need the container service, which is not started on this server.",
            400,
        )
    _executor.start(build_id)
