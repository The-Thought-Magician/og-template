"""ECS job runner: the log tail, the one place a task is marked ended, the watch hook, and the wait
and remove of one watch. No database."""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime
from typing import Any

import pytest

from app.cloud.compute import amazon_containers_jobs as jobs
from app.cloud.compute.tables_amazon_containers import EcsTask
from app.cloud.containers import ContainerError
from app.cloud.containers.errors import ContainerTimeout

NOW = datetime(2027, 1, 1, tzinfo=UTC)


class FakeDriver:
    def __init__(self, waits: list[Any], *, remove_fails: bool = False) -> None:
        self.waits = list(waits)
        self.removed: list[str] = []
        self.remove_fails = remove_fails

    async def wait(self, ref: str, timeout_s: int = 60) -> int:
        item = self.waits.pop(0)
        if isinstance(item, Exception):
            raise item
        return item

    async def logs(self, ref: str, tail: int = 200) -> str:
        return "line one\nline two"

    async def remove(self, ref: str) -> None:
        if self.remove_fails:
            raise ContainerError("gone")
        self.removed.append(ref)


class FakeWatcher:
    def __init__(self) -> None:
        self.started: list[tuple[str, str]] = []

    def start(self, task_id: str, container_id: str) -> None:
        self.started.append((task_id, container_id))


@pytest.fixture(autouse=True)
def _no_watcher() -> Any:
    jobs.set_watcher(None)
    yield
    jobs.set_watcher(None)


def test_the_tail_keeps_the_last_lines() -> None:
    assert jobs.tail_of("a\nb\nc") == "a\nb\nc"
    lines = jobs.tail_of("\n".join(str(i) for i in range(500)))
    assert lines.endswith("499")
    assert len(lines.splitlines()) == jobs.TAIL_LINES


def test_the_tail_is_cut_to_the_byte_limit_from_the_end() -> None:
    out = jobs.tail_of("x" * (jobs.TAIL_BYTES * 2) + "END")
    assert len(out.encode("utf-8")) <= jobs.TAIL_BYTES
    assert out.endswith("END")


def test_a_task_marked_ended_keeps_its_result() -> None:
    row = EcsTask(desired="RUNNING", last="RUNNING", log_tail="")
    jobs.mark_ended(row, 3, "tail", NOW)
    assert (row.desired, row.last, row.exit_code, row.log_tail) == ("STOPPED", "STOPPED", 3, "tail")
    assert row.stop_code == jobs.ENDED_CODE
    assert row.stop_reason == jobs.ENDED_REASON
    assert row.stopped_at == NOW


def test_a_watch_is_started_only_when_a_watcher_is_set() -> None:
    jobs.watch("t1", "c1")
    watcher = FakeWatcher()
    jobs.set_watcher(watcher)  # type: ignore[arg-type]
    jobs.watch("t2", "c2")
    assert watcher.started == [("t2", "c2")]


def test_the_wait_goes_on_past_a_timeout_and_returns_the_code() -> None:
    watcher = jobs.TaskWatcher(sessions=None, driver=FakeDriver([ContainerTimeout("still"), 0]))  # type: ignore[arg-type]
    assert asyncio.run(watcher._wait_end("c1")) == 0


def test_a_container_that_is_gone_has_no_code() -> None:
    watcher = jobs.TaskWatcher(sessions=None, driver=FakeDriver([ContainerError("gone")]))  # type: ignore[arg-type]
    assert asyncio.run(watcher._wait_end("c1")) is None


def test_the_tail_of_a_container_is_read_from_its_log() -> None:
    watcher = jobs.TaskWatcher(sessions=None, driver=FakeDriver([]))  # type: ignore[arg-type]
    assert asyncio.run(watcher._tail("c1")) == "line one\nline two"


def test_a_container_that_cannot_be_removed_is_left_without_a_fault() -> None:
    watcher = jobs.TaskWatcher(sessions=None, driver=FakeDriver([], remove_fails=True))  # type: ignore[arg-type]
    asyncio.run(watcher._remove("c1"))


def test_a_container_is_removed_once_its_watch_is_done() -> None:
    driver = FakeDriver([])
    watcher = jobs.TaskWatcher(sessions=None, driver=driver)  # type: ignore[arg-type]
    asyncio.run(watcher._remove("c9"))
    assert driver.removed == ["c9"]


def test_a_watch_whose_container_has_no_code_still_removes_it() -> None:
    # Without a code nothing is recorded (sessions is None would fail), and the container is still
    # removed.
    driver = FakeDriver([ContainerError("no exit code")])
    watcher = jobs.TaskWatcher(sessions=None, driver=driver)  # type: ignore[arg-type]
    asyncio.run(watcher._watch("task-1", "c1"))
    assert driver.removed == ["c1"]


def test_the_wait_gives_up_after_the_longest_wait() -> None:
    # The loop has an end: past MAX_WAITS timeouts it stops, and the read of the task marks it
    # instead.
    driver = FakeDriver([ContainerTimeout("still")] * (jobs.MAX_WAITS + 5))
    watcher = jobs.TaskWatcher(sessions=None, driver=driver)  # type: ignore[arg-type]
    assert asyncio.run(watcher._wait_end("c1")) is None
    assert len(driver.waits) == 5
