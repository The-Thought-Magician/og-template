"""The runner of ECS tasks: it waits for each task's container to end, then keeps its exit code and
the end of its log.

A task is started by RunTask or by a service. The runner starts in the background, after the call's
transaction
has ended, so it looks for the task's row for a while before it acts. When the container ends, the
row is marked
STOPPED with the exit code and the log's last lines, and the container is removed. A task the runner
never saw
end is still marked when it is read, by `refresh` in amazon_containers_tasks.py.
"""

from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.cloud.compute.tables_amazon_containers import EcsTask
from app.cloud.containers import ContainerDriver, ContainerError
from app.cloud.containers.errors import ContainerTimeout

log = logging.getLogger("app.cloud")
Sleep = Callable[[float], Awaitable[object]]
# One wait for the container to end. A timeout only means it is still running, so the watch goes on.
WAIT_SECONDS = 60
# The watch gives up after this many waits (about a week), so no loop runs without an end. The read
# still marks the task.
MAX_WAITS = 10080
# The log kept on the row: its last lines, cut to this many bytes.
TAIL_LINES = 200
TAIL_BYTES = 16 * 1024
START_TRIES = 50
START_WAIT = 0.1
ENDED_REASON = "Essential container in task exited."
ENDED_CODE = "EssentialContainerExited"

_watcher: TaskWatcher | None = None


def set_watcher(watcher: TaskWatcher | None) -> None:
    """Set once by the server at start. None leaves the results to the read of each task."""
    global _watcher
    _watcher = watcher


def watch(task_id: str, container_id: str) -> None:
    """Starts watching one task's container. Without a watcher the task is marked when it is
    read."""
    if _watcher is not None:
        _watcher.start(task_id, container_id)


def tail_of(text: str) -> str:
    """The last lines of a log, cut to the byte limit from the end, so the newest output is kept."""
    lines = text.splitlines()[-TAIL_LINES:]
    out = "\n".join(lines)
    if len(out.encode("utf-8")) > TAIL_BYTES:
        out = out.encode("utf-8")[-TAIL_BYTES:].decode("utf-8", "ignore")
    return out


class TaskWatcher:
    """Waits in the background for each started task's container to end, and keeps the result."""

    def __init__(
        self,
        sessions: async_sessionmaker[AsyncSession],
        driver: ContainerDriver,
        *,
        clock: Callable[[], float] = time.time,
        sleep: Sleep = asyncio.sleep,
    ) -> None:
        self._sessions = sessions
        self._driver = driver
        self._clock = clock
        self._sleep = sleep
        self._tasks: set[asyncio.Task[None]] = set()

    def start(self, task_id: str, container_id: str) -> None:
        task = asyncio.create_task(self.run(task_id, container_id))
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    async def aclose(self) -> None:
        """Cancels the watches. Their containers are removed when the server stops."""
        for task in list(self._tasks):
            task.cancel()
        await asyncio.gather(*self._tasks, return_exceptions=True)

    async def run(self, task_id: str, container_id: str) -> None:
        try:
            await self._watch(task_id, container_id)
        except asyncio.CancelledError:
            raise
        except Exception as error:
            # Only the type: an error can quote the task's output.
            log.error("task watch stopped on a fault: %s", type(error).__name__)
            # The watch is over, so its container is removed as the other ends are: none of ours is
            # left running with no watch.
            await self._remove(container_id)

    async def _watch(self, task_id: str, container_id: str) -> None:
        code = await self._wait_end(container_id)
        if code is not None:
            await self._record(task_id, code, await self._tail(container_id))
        # Ended, gone or not answered: the container is removed, so none of ours is left running. A
        # gone one is not an error.
        await self._remove(container_id)

    async def _wait_end(self, container_id: str) -> int | None:
        """The exit code once the container ends. None when the container is gone or has no code to
        give."""
        for _ in range(MAX_WAITS):
            try:
                return await self._driver.wait(container_id, timeout_s=WAIT_SECONDS)
            except ContainerTimeout:
                continue
            except ContainerError:
                return None
        log.error("task watch gave up after its longest wait")
        return None

    async def _tail(self, container_id: str) -> str:
        try:
            return tail_of(await self._driver.logs(container_id, tail=TAIL_LINES))
        except ContainerError:
            return ""

    async def _record(self, task_id: str, code: int, tail: str) -> None:
        """Marks the row STOPPED, once, with the result. No row in time means nothing is
        recorded."""
        for _ in range(START_TRIES):
            async with self._sessions.begin() as session:
                row = await _row(session, task_id)
                if row is not None:
                    if row.last == "RUNNING":
                        mark_ended(row, code, tail, datetime.fromtimestamp(self._clock(), tz=UTC))
                    await session.flush()
                    return
            await self._sleep(START_WAIT)

    async def _remove(self, container_id: str) -> None:
        try:
            await self._driver.remove(container_id)
        except ContainerError:
            pass


def mark_ended(row: EcsTask, code: int | None, tail: str, now: datetime) -> None:
    """The one place a task is marked stopped by its exit: desired and last state, reason, code and
    log.

    Shared with `refresh` in amazon_containers_tasks.py, so a task marked when it is read keeps the
    same result.
    """
    row.desired = "STOPPED"
    row.last = "STOPPED"
    row.stopped_at = now
    row.stop_reason = ENDED_REASON
    row.stop_code = ENDED_CODE
    row.exit_code = code
    row.log_tail = tail


async def _row(session: AsyncSession, task_id: str) -> EcsTask | None:
    # The row is locked, so two writers (this watch and a read) cannot both mark it ended.
    query = select(EcsTask).where(EcsTask.id == task_id).with_for_update()
    return (await session.execute(query)).scalar_one_or_none()
