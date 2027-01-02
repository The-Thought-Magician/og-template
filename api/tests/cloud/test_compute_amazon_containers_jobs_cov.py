"""The watch of a running ECS task (amazon_containers_jobs.py).

A task whose container ends is marked stopped with its exit code, its log's end and its container
removed. A watch that cannot finish does not leave the container behind, and a fault ends the watch
without reaching the caller.

The tasks are started through the server, and the watch is the real TaskWatcher over the app's own
sessions. Its clock and its sleep are fakes, so no test waits. No Docker and no network: the driver
is the in-memory fake of amazon_containers_support.py.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import AsyncIterator, Iterator
from typing import Any, cast

import pytest

from app.cloud.compute import amazon_containers_jobs as jobs
from app.cloud.compute.amazon_containers_common import use_driver
from app.cloud.containers import ContainerDriver, ContainerError
from app.cloud.containers.errors import ContainerTimeout

from .amazon_containers_support import Ecs, FakeDriver, add_boxes_key
from .conftest import Aws

WEB = {
    "family": "app-web",
    "containerDefinitions": [{"name": "web", "image": "nginx:1.27", "memory": 256, "cpu": 256}],
    "cpu": "256",
    "memory": "256",
}
NOW = 1_800_000_000.0


@pytest.fixture
def driver() -> Iterator[FakeDriver]:
    fake = FakeDriver()
    use_driver(cast(ContainerDriver, fake))
    yield fake
    use_driver(None)


@pytest.fixture
async def boxes(cloud: object, aws: Aws, driver: FakeDriver) -> AsyncIterator[Ecs]:
    await add_boxes_key(cloud)
    yield Ecs(Aws(aws.http, "test-boxes", "test-boxes-secret"))


@pytest.fixture
async def started(boxes: Ecs, driver: FakeDriver) -> tuple[str, str]:
    """One task run through the server: its id and its container's id."""
    await boxes.ok("CreateCluster", clusterName="app-c")
    await boxes.ok("RegisterTaskDefinition", **WEB)
    ran = await boxes.ok("RunTask", cluster="app-c", taskDefinition="app-web")
    task_id = ran["tasks"][0]["taskArn"].rsplit("/", 1)[-1]
    (container_id,) = driver.boxes
    return task_id, container_id


def _watcher(cloud: Any, driver: FakeDriver, sleeps: list[float] | None = None) -> jobs.TaskWatcher:
    async def fake_sleep(seconds: float) -> None:
        if sleeps is not None:
            sleeps.append(seconds)

    return jobs.TaskWatcher(
        cloud.state.sessions,
        cast(ContainerDriver, driver),
        clock=lambda: NOW,
        sleep=fake_sleep,
    )


async def _described(boxes: Ecs, task_id: str) -> dict[str, Any]:
    root = await boxes.ok("DescribeTasks", cluster="app-c", tasks=[task_id])
    return cast(dict[str, Any], root["tasks"][0])


async def test_a_task_whose_container_ends_is_marked_stopped_and_its_container_removed(
    cloud: object, boxes: Ecs, driver: FakeDriver, started: tuple[str, str]
) -> None:
    task_id, container_id = started
    driver.exit_all()
    await _watcher(cloud, driver).run(task_id, container_id)
    assert driver.boxes == {}
    task = await _described(boxes, task_id)
    assert task["lastStatus"] == "STOPPED"
    assert task["stoppedReason"] == "Essential container in task exited."
    assert task["containers"][0]["exitCode"] == 0


async def test_a_container_that_ends_after_a_timeout_is_still_marked(
    cloud: object,
    boxes: Ecs,
    driver: FakeDriver,
    started: tuple[str, str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    task_id, container_id = started
    waits: list[int] = []

    async def wait(ref: str, timeout_s: int = 60) -> int:
        waits.append(timeout_s)
        if len(waits) == 1:
            raise ContainerTimeout("still running")
        return 3

    monkeypatch.setattr(driver, "wait", wait)
    await _watcher(cloud, driver).run(task_id, container_id)
    assert waits == [jobs.WAIT_SECONDS, jobs.WAIT_SECONDS]
    assert driver.boxes == {}
    task = await _described(boxes, task_id)
    assert task["containers"][0]["exitCode"] == 3


async def test_a_watch_that_never_sees_the_end_gives_up_and_removes_the_container(
    cloud: object,
    driver: FakeDriver,
    started: tuple[str, str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    task_id, container_id = started
    monkeypatch.setattr(jobs, "MAX_WAITS", 2)
    waits: list[int] = []

    async def always_timeout(ref: str, timeout_s: int = 60) -> int:
        waits.append(timeout_s)
        raise ContainerTimeout("still running")

    monkeypatch.setattr(driver, "wait", always_timeout)
    await _watcher(cloud, driver).run(task_id, container_id)
    assert len(waits) == 2
    assert driver.boxes == {}


async def test_a_container_that_is_gone_is_not_recorded_and_a_failed_removal_is_not_an_error(
    cloud: object,
    driver: FakeDriver,
    started: tuple[str, str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    task_id, container_id = started

    async def gone(ref: str, timeout_s: int = 60) -> int:
        raise ContainerError("The container is gone.")

    async def refuse_remove(ref: str) -> None:
        raise ContainerError("The driver would not remove it.")

    monkeypatch.setattr(driver, "wait", gone)
    monkeypatch.setattr(driver, "remove", refuse_remove)
    await _watcher(cloud, driver).run(task_id, container_id)
    assert container_id in driver.boxes


async def test_a_task_that_is_never_found_is_not_marked_after_the_tries(
    cloud: object, driver: FakeDriver, started: tuple[str, str]
) -> None:
    _, container_id = started
    driver.exit_all()
    sleeps: list[float] = []
    await _watcher(cloud, driver, sleeps).run("no-such-task", container_id)
    assert len(sleeps) == jobs.START_TRIES
    assert sleeps[0] == jobs.START_WAIT
    assert driver.boxes == {}


async def test_a_log_that_cannot_be_read_leaves_the_tail_empty(
    cloud: object,
    boxes: Ecs,
    driver: FakeDriver,
    started: tuple[str, str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    task_id, container_id = started
    driver.exit_all()

    async def no_logs(ref: str, tail: int = 200) -> str:
        raise ContainerError("No logs.")

    monkeypatch.setattr(driver, "logs", no_logs)
    await _watcher(cloud, driver).run(task_id, container_id)
    task = await _described(boxes, task_id)
    assert task["lastStatus"] == "STOPPED"
    assert task["containers"][0]["exitCode"] == 0


async def test_a_fault_in_the_watch_ends_it_and_is_logged_by_type_only(
    cloud: object,
    driver: FakeDriver,
    started: tuple[str, str],
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    task_id, container_id = started

    async def broken(ref: str, timeout_s: int = 60) -> int:
        raise RuntimeError("the output said a secret")

    monkeypatch.setattr(driver, "wait", broken)
    with caplog.at_level(logging.ERROR, logger="app.cloud"):
        await _watcher(cloud, driver).run(task_id, container_id)
    assert "task watch stopped on a fault: RuntimeError" in caplog.text
    assert "the output said a secret" not in caplog.text
    assert driver.boxes == {}


async def test_closing_the_watcher_cancels_a_watch_and_keeps_its_container(
    cloud: object,
    driver: FakeDriver,
    started: tuple[str, str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    task_id, container_id = started
    waiting = asyncio.Event()

    async def forever(ref: str, timeout_s: int = 60) -> int:
        waiting.set()
        await asyncio.Event().wait()
        return 0

    monkeypatch.setattr(driver, "wait", forever)
    watcher = _watcher(cloud, driver)
    watcher.start(task_id, container_id)
    await waiting.wait()
    await watcher.aclose()
    assert not watcher._tasks
    assert container_id in driver.boxes


async def test_a_started_watch_finishes_on_its_own_and_is_forgotten(
    cloud: object,
    boxes: Ecs,
    driver: FakeDriver,
    started: tuple[str, str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    task_id, container_id = started
    driver.exit_all()
    removed = asyncio.Event()
    remove_box = driver.remove

    async def remove_and_tell(ref: str) -> None:
        await remove_box(ref)
        removed.set()

    monkeypatch.setattr(driver, "remove", remove_and_tell)
    watcher = _watcher(cloud, driver)
    watcher.start(task_id, container_id)
    await removed.wait()
    await watcher.aclose()
    assert driver.boxes == {}
    task = await _described(boxes, task_id)
    assert task["lastStatus"] == "STOPPED"


async def test_a_task_stopped_by_hand_keeps_its_reason_when_its_watch_ends(
    cloud: object,
    boxes: Ecs,
    driver: FakeDriver,
    started: tuple[str, str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    task_id, container_id = started
    await boxes.ok("StopTask", cluster="app-c", task=task_id, reason="by hand")

    async def ended(ref: str, timeout_s: int = 60) -> int:
        return 0

    monkeypatch.setattr(driver, "wait", ended)
    await _watcher(cloud, driver).run(task_id, container_id)
    task = await _described(boxes, task_id)
    assert task["stoppedReason"] == "by hand"
