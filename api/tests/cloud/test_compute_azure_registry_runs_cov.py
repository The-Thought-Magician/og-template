"""Azure Container Registry runs on the build runner: the log budget and its one cut, a runner
closed while a step is going, a run that is not there, a run canceled while queued, a time limit
that ends before the first step, a box that refuses a step, a fault while a run starts, a run that
another session finished, a run canceled as its box starts, and a box that cannot be stopped. The
container driver is a fake: no container starts."""

import asyncio
from collections.abc import Callable, Iterator
from types import SimpleNamespace
from typing import cast

import pytest
from fastapi import FastAPI

from app.cloud.compute import azure_registry_runs
from app.cloud.compute.settings_azure_registry import AzureRegistrySettings
from app.cloud.compute.tables_azure_registry_runs import CloudAcrRun
from app.cloud.containers import ContainerDriver, ContainerError, ContainerSpec
from app.config import Settings
from tests.cloud.test_compute_azure_registry_runs import (  # noqa: F401 (the fixture is used)
    API,
    CLOCK,
    REG,
    TASK_API,
    FakeDriver,
    Queue,
    encode,
    json_of,
    log_link_parts,
    make_runner,
    queue,
    send,
    text_of,
)

TWO_STEPS = "steps:\n  - cmd: echo one\n  - cmd: echo two\n"


async def _queued(
    cloud: FastAPI, settings: Settings, queue: Queue, text: str = "steps:\n  - cmd: echo hi\n"
) -> tuple[int, str]:
    """A registry, then one encoded run of `text`. Returns the run's row id and its run id."""
    await send(cloud, settings, "PUT", REG, {"location": "eastus"}, query=API)
    run = json_of(
        await send(
            cloud,
            settings,
            "POST",
            f"{REG}/scheduleRun",
            {"type": "EncodedTaskRunRequest", "encodedTaskContent": encode(text)},
            query=TASK_API,
        )
    )
    return queue.pks[-1], run["runId"]


async def _log_text(cloud: FastAPI, settings: Settings, run_id: str) -> str:
    link = json_of(
        await send(cloud, settings, "POST", f"{REG}/runs/{run_id}/listLogSasUrl", query=TASK_API)
    )["logLink"]
    path, query = log_link_parts(link)
    return text_of(await send(cloud, settings, "GET", path, query=query))


async def _run_state(cloud: FastAPI, settings: Settings, run_id: str) -> dict:
    return json_of(await send(cloud, settings, "GET", f"{REG}/runs/{run_id}", query=TASK_API))


def _runner_at(
    cloud: FastAPI, driver: FakeDriver, clock: Callable[[], float]
) -> azure_registry_runs.RunRunner:
    """A runner whose clock is the test's own, so a time limit can be passed on purpose."""

    async def no_sleep(_seconds: float) -> None:
        return None

    return azure_registry_runs.RunRunner(
        cloud.state.sessions,
        cast(ContainerDriver, driver),
        AzureRegistrySettings(),
        clock=clock,
        sleep=no_sleep,
    )


@pytest.fixture
def small_log(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """A run's log of one kilobyte, so a step's output passes the limit."""
    monkeypatch.setenv("CLOUD_AZURE_REGISTRY_RUN_LOG_KB", "1")
    yield


async def test_a_log_past_its_limit_is_cut_once_and_the_steps_after_it_add_nothing(
    cloud: FastAPI, cloud_settings: Settings, queue: Queue, small_log: None
) -> None:
    pk, run_id = await _queued(cloud, cloud_settings, queue, TWO_STEPS)
    driver = FakeDriver(codes=(0, 0), output="x" * 2000)
    await make_runner(cloud, driver).run(pk)
    text = await _log_text(cloud, cloud_settings, run_id)
    assert text.count(azure_registry_runs.CUT) == 1
    assert "Step 1/2: echo one" in text
    assert "Step 2/2" not in text
    assert (await _run_state(cloud, cloud_settings, run_id))["status"] == "Succeeded"


async def test_closing_the_runner_cancels_a_step_in_progress_and_returns(
    cloud: FastAPI, cloud_settings: Settings, queue: Queue
) -> None:
    pk, _ = await _queued(cloud, cloud_settings, queue)
    started = asyncio.Event()
    stopped: list[int] = []

    async def hold(count: int) -> None:
        started.set()
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            stopped.append(count)
            raise

    runner = make_runner(cloud, FakeDriver(codes=(0,), hook=hold))
    runner.start(pk)
    await started.wait()
    await runner.aclose()
    assert stopped == [1]


async def test_a_run_that_is_not_in_the_database_is_never_handed_to_a_box(
    cloud: FastAPI,
) -> None:
    driver = FakeDriver()
    await make_runner(cloud, driver).run(999_999)
    assert driver.runs == []


async def test_a_run_canceled_while_queued_ends_as_canceled_and_no_box_starts(
    cloud: FastAPI, cloud_settings: Settings, queue: Queue
) -> None:
    pk, run_id = await _queued(cloud, cloud_settings, queue)
    async with cloud.state.sessions.begin() as session:
        row = await session.get(CloudAcrRun, pk)
        assert row is not None
        row.cancel_requested = True
    driver = FakeDriver()
    await make_runner(cloud, driver).run(pk)
    assert driver.runs == []
    state = await _run_state(cloud, cloud_settings, run_id)
    assert state["status"] == "Canceled" and state["finishTime"] is not None


async def test_a_run_past_its_time_limit_before_a_step_ends_as_timeout(
    cloud: FastAPI, cloud_settings: Settings, queue: Queue
) -> None:
    pk, run_id = await _queued(cloud, cloud_settings, queue)
    seen: list[float] = []

    def clock() -> float:
        # The run is started and its deadline is set on time; the first step starts far past it.
        seen.append(CLOCK)
        return CLOCK if len(seen) <= 2 else CLOCK + 10_000

    driver = FakeDriver(codes=(0,))
    await _runner_at(cloud, driver, clock).run(pk)
    assert driver.execs == []
    assert (await _run_state(cloud, cloud_settings, run_id))["status"] == "Timeout"


async def test_a_step_the_box_refuses_to_run_ends_the_run_as_failed_with_its_message(
    cloud: FastAPI, cloud_settings: Settings, queue: Queue
) -> None:
    pk, run_id = await _queued(cloud, cloud_settings, queue)

    async def refuse(count: int) -> None:
        raise ContainerError("The step cannot run in the box.")

    driver = FakeDriver(codes=(0,), hook=refuse)
    await make_runner(cloud, driver).run(pk)
    state = await _run_state(cloud, cloud_settings, run_id)
    assert state["status"] == "Failed"
    assert state["runErrorMessage"] == "A step of the run failed."
    text = await _log_text(cloud, cloud_settings, run_id)
    assert "Step 1/1: echo hi" in text and "The step cannot run in the box." in text
    assert driver.stopped == ["box-1"] and driver.removed == ["box-1"]


async def test_a_fault_while_a_run_starts_ends_it_as_error_and_says_nothing_of_the_fault(
    cloud: FastAPI, cloud_settings: Settings, queue: Queue
) -> None:
    pk, run_id = await _queued(cloud, cloud_settings, queue)
    await make_runner(cloud, FakeDriver(fail_run=RuntimeError("The driver broke."))).run(pk)
    state = await _run_state(cloud, cloud_settings, run_id)
    assert state["status"] == "Error"
    assert state["runErrorMessage"] == "The run stopped on a fault on this machine."


async def test_a_fault_that_cannot_be_recorded_does_not_escape_the_runner(
    cloud: FastAPI, cloud_settings: Settings, queue: Queue, monkeypatch: pytest.MonkeyPatch
) -> None:
    pk, _ = await _queued(cloud, cloud_settings, queue)
    driver = FakeDriver(fail_run=RuntimeError("The driver broke."))
    runner = make_runner(cloud, driver)

    async def cannot_record(run_pk: int, result: str, message: str) -> None:
        raise RuntimeError("The database is gone.")

    monkeypatch.setattr(runner, "_finish", cannot_record)
    await runner.run(pk)
    assert driver.removed == []


async def test_a_run_another_session_finished_keeps_its_result(
    cloud: FastAPI, cloud_settings: Settings, queue: Queue
) -> None:
    pk, run_id = await _queued(cloud, cloud_settings, queue)

    async def finish_elsewhere(count: int) -> None:
        async with cloud.state.sessions.begin() as session:
            row = await session.get(CloudAcrRun, pk)
            assert row is not None
            row.status = "Canceled"

    await make_runner(cloud, FakeDriver(codes=(0,), hook=finish_elsewhere)).run(pk)
    assert (await _run_state(cloud, cloud_settings, run_id))["status"] == "Canceled"


async def test_a_box_that_cannot_be_stopped_is_still_removed_and_the_run_succeeds(
    cloud: FastAPI, cloud_settings: Settings, queue: Queue, monkeypatch: pytest.MonkeyPatch
) -> None:
    pk, run_id = await _queued(cloud, cloud_settings, queue)
    driver = FakeDriver(codes=(0,))

    async def cannot_stop(ref: str, grace_s: int = 10) -> None:
        raise ContainerError("The box is already gone.")

    monkeypatch.setattr(driver, "stop", cannot_stop)
    await make_runner(cloud, driver).run(pk)
    assert driver.removed == ["box-1"]
    assert (await _run_state(cloud, cloud_settings, run_id))["status"] == "Succeeded"


async def test_a_run_canceled_as_its_box_starts_keeps_the_canceled_status(
    cloud: FastAPI, cloud_settings: Settings, queue: Queue, monkeypatch: pytest.MonkeyPatch
) -> None:
    pk, run_id = await _queued(cloud, cloud_settings, queue)
    driver = FakeDriver(codes=(0,))
    start_box = driver.run

    async def cancel_while_starting(spec: ContainerSpec) -> SimpleNamespace:
        async with cloud.state.sessions.begin() as session:
            row = await session.get(CloudAcrRun, pk)
            assert row is not None
            row.status = "Canceled"
        return await start_box(spec)

    monkeypatch.setattr(driver, "run", cancel_while_starting)
    await make_runner(cloud, driver).run(pk)
    assert (await _run_state(cloud, cloud_settings, run_id))["status"] == "Canceled"
