"""Azure Pipelines builds on the runner: each step in order with its timeline and log, the result
of a failed step under each condition and flag, a cancel before and during a build, the time limit,
a box that refuses or fails a step, a fault that ends a build, the log budget, and the handoff to
the runner. The container driver is a fake (from the registry runs tests): no container starts."""

import asyncio
from collections.abc import Callable
from typing import Any, cast

import pytest
from fastapi import FastAPI
from sqlalchemy import select

from app.cloud.call import Refused
from app.cloud.compute import azure_pipelines_run as run_mod
from app.cloud.compute.settings_azure_pipelines import AzurePipelinesSettings
from app.cloud.compute.tables_azure_pipelines import (
    AzurePipelineBuild,
    AzurePipelineDefinition,
    AzurePipelineLog,
)
from app.cloud.containers import ContainerDriver, ContainerError
from tests.cloud.test_compute_azure_registry_runs import CLOCK, FakeDriver

ORG = "org1"
PROJECT = "proj1"


def fixed_clock() -> float:
    return CLOCK


def make_runner(
    cloud: FastAPI,
    driver: FakeDriver,
    settings: AzurePipelinesSettings | None = None,
    clock: Callable[[], float] = fixed_clock,
) -> run_mod.AzureRunner:
    async def no_sleep(_seconds: float) -> None:
        return None

    return run_mod.AzureRunner(
        cloud.state.sessions,
        cast(ContainerDriver, driver),
        settings or AzurePipelinesSettings(),
        clock=clock,
        sleep=no_sleep,
    )


async def make_build(
    cloud: FastAPI,
    steps: list[dict[str, Any]],
    *,
    extra: dict[str, Any] | None = None,
    cancel: bool = False,
) -> int:
    """A definition and one queued build of it, as the queue call would keep them."""
    async with cloud.state.sessions.begin() as session:
        definition = AzurePipelineDefinition(organization=ORG, project=PROJECT, name="def1")
        session.add(definition)
        await session.flush()
        body: dict[str, Any] = {
            "definition": {"name": "def1"},
            "process": {"phases": [{"steps": steps}]},
            "variables": {"Build.Tag": {"value": "v1"}},
            "jobTimeoutInMinutes": 60,
        }
        build = AzurePipelineBuild(
            organization=ORG,
            project=PROJECT,
            definition_id=definition.id,
            number="7",
            status="notStarted",
            cancel_requested=cancel,
            body=body | (extra or {}),
        )
        session.add(build)
        await session.flush()
        return build.id


async def read_build(cloud: FastAPI, build_id: int) -> dict[str, Any]:
    async with cloud.state.sessions.begin() as session:
        row = await session.get(AzurePipelineBuild, build_id)
        assert row is not None
        return {
            "status": row.status,
            "result": row.result,
            "timeline": list(row.timeline),
            "cancel_requested": row.cancel_requested,
        }


async def read_logs(cloud: FastAPI, build_id: int) -> dict[int, str]:
    async with cloud.state.sessions.begin() as session:
        rows = await session.scalars(
            select(AzurePipelineLog)
            .where(AzurePipelineLog.build_id == build_id)
            .order_by(AzurePipelineLog.log_id)
        )
        return {row.log_id: row.content for row in rows}


def summary(timeline: list[dict[str, Any]]) -> list[tuple[str, str]]:
    return [(record["name"], record["result"]) for record in timeline]


async def test_a_build_runs_each_step_in_order_and_keeps_its_timeline_and_logs(
    cloud: FastAPI,
) -> None:
    build_id = await make_build(
        cloud,
        [
            {"displayName": "one", "inputs": {"script": "echo $(Build.BuildId)"}},
            {"displayName": "two", "inputs": {"script": "echo two"}},
        ],
    )
    driver = FakeDriver(codes=(0, 0), output="out\n")
    await make_runner(cloud, driver).run(build_id)
    assert driver.execs == [["sh", "-c", "echo ${BUILD_BUILDID}"], ["sh", "-c", "echo two"]]
    env = driver.runs[0].env
    assert env["BUILD_BUILDID"] == str(build_id)
    assert env["BUILD_BUILDNUMBER"] == "7" and env["BUILD_DEFINITIONNAME"] == "def1"
    assert env["SYSTEM_TEAMPROJECT"] == PROJECT and env["BUILD_TAG"] == "v1"
    assert driver.stopped == ["box-1"] and driver.removed == ["box-1"]
    built = await read_build(cloud, build_id)
    assert built["status"] == "completed" and built["result"] == "succeeded"
    assert summary(built["timeline"]) == [
        ("Agent job", "succeeded"),
        ("one", "succeeded"),
        ("two", "succeeded"),
    ]
    job, first = built["timeline"][0], built["timeline"][1]
    assert job["type"] == "Job" and job["parentId"] is None
    assert first["parentId"] == job["id"] and first["log"] == {"id": 1, "type": "Container"}
    logs = await read_logs(cloud, build_id)
    assert sorted(logs) == [1, 2]
    assert logs[1].startswith("$ one\n") and "out\n" in logs[1]
    assert "The step exited with code 0." in logs[2]


async def test_a_failed_step_skips_the_steps_that_need_success_and_runs_the_always_ones(
    cloud: FastAPI,
) -> None:
    build_id = await make_build(
        cloud,
        [
            {"displayName": "bad"},
            {"displayName": "after"},
            {"displayName": "always", "condition": "always()"},
        ],
    )
    driver = FakeDriver(codes=(1, 0))
    await make_runner(cloud, driver).run(build_id)
    assert driver.execs == [["sh", "-c", ""], ["sh", "-c", ""]]
    built = await read_build(cloud, build_id)
    assert built["result"] == "failed"
    assert summary(built["timeline"]) == [
        ("Agent job", "failed"),
        ("bad", "failed"),
        ("after", "skipped"),
        ("always", "succeeded"),
    ]


async def test_a_failed_step_that_continues_on_error_does_not_fail_the_build(
    cloud: FastAPI,
) -> None:
    build_id = await make_build(
        cloud,
        [{"displayName": "soft", "continueOnError": True}, {"displayName": "next"}],
    )
    await make_runner(cloud, FakeDriver(codes=(1, 0))).run(build_id)
    built = await read_build(cloud, build_id)
    assert built["result"] == "succeeded"
    assert summary(built["timeline"])[1:] == [("soft", "failed"), ("next", "succeeded")]


async def test_a_step_that_runs_only_after_a_failure_is_skipped_while_all_is_well(
    cloud: FastAPI,
) -> None:
    build_id = await make_build(
        cloud,
        [{"displayName": "ok"}, {"displayName": "only on failure", "condition": "failed()"}],
    )
    driver = FakeDriver(codes=(0,))
    await make_runner(cloud, driver).run(build_id)
    assert len(driver.execs) == 1
    built = await read_build(cloud, build_id)
    assert summary(built["timeline"])[2] == ("only on failure", "skipped")
    assert built["result"] == "succeeded"


async def test_a_disabled_step_is_skipped_and_never_run(cloud: FastAPI) -> None:
    build_id = await make_build(
        cloud, [{"displayName": "off", "enabled": False}, {"displayName": "on"}]
    )
    driver = FakeDriver(codes=(0,))
    await make_runner(cloud, driver).run(build_id)
    assert len(driver.execs) == 1
    built = await read_build(cloud, build_id)
    assert summary(built["timeline"])[1:] == [("off", "skipped"), ("on", "succeeded")]


async def test_a_build_canceled_before_it_starts_never_reaches_a_box(cloud: FastAPI) -> None:
    build_id = await make_build(cloud, [{"displayName": "one"}], cancel=True)
    driver = FakeDriver()
    await make_runner(cloud, driver).run(build_id)
    assert driver.runs == []
    built = await read_build(cloud, build_id)
    assert built["status"] == "completed" and built["result"] == "canceled"


async def test_a_build_canceled_during_a_step_cancels_the_steps_after_it(cloud: FastAPI) -> None:
    build_id = await make_build(cloud, [{"displayName": "one"}, {"displayName": "two"}])

    async def cancel_now(count: int) -> None:
        async with cloud.state.sessions.begin() as session:
            row = await session.get(AzurePipelineBuild, build_id)
            assert row is not None
            row.cancel_requested = True

    driver = FakeDriver(codes=(0,), hook=cancel_now)
    await make_runner(cloud, driver).run(build_id)
    assert len(driver.execs) == 1
    built = await read_build(cloud, build_id)
    assert built["result"] == "canceled"
    assert summary(built["timeline"])[2] == ("two", "canceled")
    assert "The build was cancelled before this step." in (await read_logs(cloud, build_id))[2]


async def test_a_step_past_the_time_limit_of_the_build_fails_without_a_box_call(
    cloud: FastAPI,
) -> None:
    build_id = await make_build(cloud, [{"displayName": "slow"}], extra={"jobTimeoutInMinutes": 1})
    seen: list[float] = []

    def late_clock() -> float:
        # The build starts and its deadline is set on time; the step starts past the deadline.
        seen.append(CLOCK)
        return CLOCK if len(seen) <= 2 else CLOCK + 10_000

    driver = FakeDriver(codes=(0,))
    await make_runner(cloud, driver, clock=late_clock).run(build_id)
    assert driver.execs == []
    built = await read_build(cloud, build_id)
    assert built["result"] == "failed"
    assert (
        "The step ran past its time limit and was stopped." in (await read_logs(cloud, build_id))[1]
    )


async def test_a_box_that_fails_a_step_fails_the_build_and_keeps_the_message(
    cloud: FastAPI,
) -> None:
    build_id = await make_build(cloud, [{"displayName": "slow"}])

    async def refuse(count: int) -> None:
        raise ContainerError("The box lost its step.")

    await make_runner(cloud, FakeDriver(codes=(0,), hook=refuse)).run(build_id)
    built = await read_build(cloud, build_id)
    assert built["result"] == "failed"
    text = (await read_logs(cloud, build_id))[1]
    assert text.startswith("$ slow\n") and "The box lost its step." in text


async def test_a_box_that_cannot_start_fails_the_build_with_its_own_message(
    cloud: FastAPI,
) -> None:
    build_id = await make_build(cloud, [{"displayName": "one"}])
    driver = FakeDriver(fail_run=ContainerError("No box could start."))
    await make_runner(cloud, driver).run(build_id)
    built = await read_build(cloud, build_id)
    assert built["result"] == "failed"
    assert summary(built["timeline"]) == [("Agent job", "failed")]
    assert "No box could start." in (await read_logs(cloud, build_id))[1]
    assert driver.removed == []


async def test_a_fault_in_a_build_ends_it_as_failed_with_no_timeline(cloud: FastAPI) -> None:
    build_id = await make_build(cloud, [{"displayName": "one"}])
    await make_runner(cloud, FakeDriver(fail_run=RuntimeError("The driver broke."))).run(build_id)
    built = await read_build(cloud, build_id)
    assert built["status"] == "completed" and built["result"] == "failed"
    assert built["timeline"] == []


async def test_a_build_another_session_completed_keeps_its_result(cloud: FastAPI) -> None:
    build_id = await make_build(cloud, [{"displayName": "one"}])

    async def complete_elsewhere(count: int) -> None:
        async with cloud.state.sessions.begin() as session:
            row = await session.get(AzurePipelineBuild, build_id)
            assert row is not None
            row.status, row.result = "completed", "canceled"

    await make_runner(cloud, FakeDriver(codes=(0,), hook=complete_elsewhere)).run(build_id)
    built = await read_build(cloud, build_id)
    assert built["status"] == "completed" and built["result"] == "canceled"


async def test_the_log_budget_writes_its_cut_once_across_all_the_steps(cloud: FastAPI) -> None:
    build_id = await make_build(cloud, [{"displayName": "one"}, {"displayName": "two"}])
    settings = AzurePipelinesSettings(azure_pipelines_max_log_kb=1)
    driver = FakeDriver(codes=(0, 0), output="x" * 2000)
    await make_runner(cloud, driver, settings).run(build_id)
    logs = await read_logs(cloud, build_id)
    assert sum(text.count(run_mod.CUT) for text in logs.values()) == 1
    assert logs[2] == ""


async def test_an_error_that_stops_a_build_after_a_step_is_added_to_the_first_log(
    cloud: FastAPI, monkeypatch: pytest.MonkeyPatch
) -> None:
    build_id = await make_build(
        cloud,
        [
            {"displayName": "one", "inputs": {"script": "echo one"}},
            {"displayName": "two", "inputs": {"script": "echo two"}},
        ],
    )
    real = run_mod.step_command

    def picky(script: str, folder: str) -> tuple[str, ...]:
        if script == "echo two":
            raise ContainerError("The folder is not usable.")
        return real(script, folder)

    monkeypatch.setattr(run_mod, "step_command", picky)
    await make_runner(cloud, FakeDriver(codes=(0,))).run(build_id)
    built = await read_build(cloud, build_id)
    assert built["result"] == "failed"
    text = (await read_logs(cloud, build_id))[1]
    assert text.startswith("$ one\n") and text.endswith("The folder is not usable.\n")


async def test_a_queued_build_with_no_runner_is_refused_at_the_door() -> None:
    run_mod.use_runner(None)
    with pytest.raises(Refused) as refused:
        run_mod.start(1)
    assert refused.value.code == "FAILED_PRECONDITION"


async def test_a_queued_build_is_handed_to_the_runner_and_closing_it_cancels_the_step(
    cloud: FastAPI,
) -> None:
    build_id = await make_build(cloud, [{"displayName": "one"}])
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
    run_mod.use_runner(runner)
    try:
        run_mod.start(build_id)
        await started.wait()
        await runner.aclose()
    finally:
        run_mod.use_runner(None)
    assert stopped == [1]


async def test_a_build_that_is_not_in_the_database_is_never_started(cloud: FastAPI) -> None:
    driver = FakeDriver()
    await make_runner(cloud, driver).run(999_999)
    assert driver.runs == []


async def test_a_build_that_is_already_in_progress_is_left_as_it_is(cloud: FastAPI) -> None:
    build_id = await make_build(cloud, [{"displayName": "one"}])
    async with cloud.state.sessions.begin() as session:
        row = await session.get(AzurePipelineBuild, build_id)
        assert row is not None
        row.status = "inProgress"
    driver = FakeDriver()
    await make_runner(cloud, driver).run(build_id)
    assert driver.runs == []
    assert (await read_build(cloud, build_id))["status"] == "inProgress"


async def test_a_fault_that_cannot_be_recorded_does_not_escape_the_build_runner(
    cloud: FastAPI, monkeypatch: pytest.MonkeyPatch
) -> None:
    build_id = await make_build(cloud, [{"displayName": "one"}])
    runner = make_runner(cloud, FakeDriver(fail_run=RuntimeError("The driver broke.")))

    async def cannot_record(
        build: int, result: str, timeline: list[dict[str, Any]], job_id: str | None
    ) -> None:
        raise RuntimeError("The database is gone.")

    monkeypatch.setattr(runner, "_finish", cannot_record)
    await runner.run(build_id)


async def test_a_box_that_cannot_be_stopped_is_still_removed(
    cloud: FastAPI, monkeypatch: pytest.MonkeyPatch
) -> None:
    build_id = await make_build(cloud, [{"displayName": "one"}])
    driver = FakeDriver(codes=(0,))

    async def cannot_stop(ref: str, grace_s: int = 10) -> None:
        raise ContainerError("The box is already gone.")

    monkeypatch.setattr(driver, "stop", cannot_stop)
    await make_runner(cloud, driver).run(build_id)
    assert driver.removed == ["box-1"]
    assert (await read_build(cloud, build_id))["result"] == "succeeded"


async def test_a_build_deleted_while_its_log_is_kept_ends_without_a_fault(
    cloud: FastAPI, monkeypatch: pytest.MonkeyPatch
) -> None:
    build_id = await make_build(cloud, [{"displayName": "one"}])
    driver = FakeDriver(codes=(0,))
    runner = make_runner(cloud, driver)
    kept = runner._log

    async def log_then_delete(build: int, log_id: int, text: str) -> None:
        await kept(build, log_id, text)
        async with cloud.state.sessions.begin() as session:
            row = await session.get(AzurePipelineBuild, build)
            assert row is not None
            await session.delete(row)

    monkeypatch.setattr(runner, "_log", log_then_delete)
    await runner.run(build_id)
    assert driver.removed == ["box-1"]
    async with cloud.state.sessions.begin() as session:
        assert await session.get(AzurePipelineBuild, build_id) is None
