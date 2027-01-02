"""Builds run in the background: the phases and their commands, the log, the stop, the deadline and
the faults. The box driver is an in-memory fake, so no Docker runs.

The key may use every project name, so it is made with `function_prefix` set to "".
"""

import asyncio
import json
from collections.abc import AsyncIterator, Iterator
from typing import Any, cast

import pytest
from fastapi import FastAPI
from sqlalchemy import select

from app.cloud.auth import add_key
from app.cloud.compute.amazon_functions_common import use_settings
from app.cloud.compute.amazon_functions_execute import Executor, set_executor
from app.cloud.compute.settings_compute import ComputeSettings
from app.cloud.compute.tables_compute import CloudBuild
from app.cloud.containers import ContainerDriver, ContainerError, ContainerSpec, Started
from app.cloud.containers.driver import ExecResult

from .conftest import SECRET, Aws

TARGET = "application/x-amz-json-1.1"


class Clock:
    """The time of the build. A test moves it on to make the build run past its deadline."""

    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


class BoxDriver:
    """The calls a build makes on the box driver, in memory. Each test scripts what they return."""

    def __init__(self) -> None:
        self.runs: list[ContainerSpec] = []
        self.commands: list[list[str]] = []
        self.removed: list[str] = []
        self.pulled: list[str] = []
        self.exit_codes: list[int] = []
        self.output = "ok\n"
        self.run_error: str | None = None
        self.execute_error: str | None = None
        self.stop_error: str | None = None
        self.pull_error: Exception | None = None
        self.on_execute: Any = None
        self.block: asyncio.Event | None = None
        self.reached = asyncio.Event()

    async def image_pull(self, ref: str) -> None:
        self.pulled.append(ref)
        if self.pull_error is not None:
            raise self.pull_error

    async def run(self, spec: ContainerSpec) -> Started:
        if self.run_error is not None:
            raise ContainerError(self.run_error)
        self.runs.append(spec)
        return Started(id="box-1", name=spec.name, network="net", ports={})

    async def execute(
        self, ref: str, command: list[str], timeout_s: int = 60, *, env: Any = None
    ) -> ExecResult:
        self.commands.append(command)
        self.reached.set()
        if self.block is not None:
            await self.block.wait()
        if self.on_execute is not None:
            await self.on_execute()
        if self.execute_error is not None:
            raise ContainerError(self.execute_error)
        code = self.exit_codes.pop(0) if self.exit_codes else 0
        return ExecResult(exit_code=code, output=self.output)

    async def stop(self, ref: str, grace_s: int = 10) -> None:
        if self.stop_error is not None:
            raise ContainerError(self.stop_error)

    async def remove(self, ref: str) -> None:
        self.removed.append(ref)


class Hold(Executor):
    """Takes a build without running it, so the test runs it itself, step by step."""

    def __init__(self, cloud: FastAPI) -> None:
        super().__init__(
            cloud.state.sessions,
            cast(ContainerDriver, BoxDriver()),
            ComputeSettings(),
        )
        self.held: list[str] = []

    def start(self, build_id: str) -> None:
        self.held.append(build_id)


async def nap(_: float) -> None:
    return None


@pytest.fixture
def builds_on() -> Iterator[None]:
    use_settings(ComputeSettings.model_validate({"builds_enabled": True}))
    yield None
    use_settings(None)


@pytest.fixture
async def build_client(aws: Aws, cloud: FastAPI) -> AsyncIterator[Aws]:
    async with cloud.state.sessions.begin() as session:
        await add_key(session, SECRET, None, None, "run-key", "run-secret", function_prefix="")
    yield Aws(aws.http, "run-key", "run-secret")


@pytest.fixture
def holder(cloud: FastAPI) -> Iterator[Hold]:
    hold = Hold(cloud)
    set_executor(hold)
    yield hold
    set_executor(None)


async def codebuild(client: Aws, operation: str, body: dict[str, Any]) -> Any:
    headers = {"content-type": TARGET, "x-amz-target": f"CodeBuild_20161006.{operation}"}
    return await client.send("POST", "/", json.dumps(body).encode(), headers, "codebuild")


def buildspec(**phases: list[str]) -> str:
    body = {"version": "0.2", "phases": {name: {"commands": cmds} for name, cmds in phases.items()}}
    return json.dumps(body)


async def start(client: Aws, name: str, spec: str, compute: str = "BUILD_GENERAL1_SMALL") -> str:
    """A project and one build of it, kept as running. Returns the build's ID."""
    project = {
        "name": name,
        "source": {"type": "NO_SOURCE", "buildspec": spec},
        "artifacts": {"type": "NO_ARTIFACTS"},
        "environment": {"type": "LINUX_CONTAINER", "image": "alpine:3.20", "computeType": compute},
        "serviceRole": "arn:aws:iam::000000000000:role/build",
    }
    await codebuild(client, "CreateProject", project)
    started = await codebuild(client, "StartBuild", {"projectName": name})
    assert started.status_code == 200
    return str(started.json()["build"]["id"])


async def saved(cloud: FastAPI, build_id: str) -> dict[str, Any]:
    """What the build's record keeps, read inside its own transaction."""
    async with cloud.state.sessions.begin() as session:
        row = await session.scalar(select(CloudBuild).where(CloudBuild.build_id == build_id))
        assert row is not None
        return {
            "status": row.status,
            "logs": row.logs,
            "current": row.current_phase,
            "phases": [p["phaseType"] for p in row.phases],
            "stop": row.stop_requested,
        }


def runner(cloud: FastAPI, box: BoxDriver, clock: Clock | None = None, **limits: Any) -> Executor:
    settings = ComputeSettings.model_validate({"builds_enabled": True} | limits)
    return Executor(
        cloud.state.sessions,
        cast(ContainerDriver, box),
        settings,
        clock=clock or Clock(),
        sleep=nap,
    )


async def test_a_build_runs_its_phases_in_order_and_succeeds(
    cloud: FastAPI, build_client: Aws, builds_on: None, holder: Hold
) -> None:
    build_id = await start(
        build_client, "phases-ok", buildspec(install=["one"], build=["two", "three"])
    )
    box = BoxDriver()
    await runner(cloud, box).run(build_id)

    assert box.commands == [
        ["sh", "-c", "one"],
        ["sh", "-c", "two"],
        ["sh", "-c", "three"],
    ]
    assert box.removed == ["box-1"]
    record = await saved(cloud, build_id)
    assert record["status"] == "SUCCEEDED"
    assert record["current"] == "COMPLETED"
    assert record["phases"] == ["PROVISIONING", "INSTALL", "BUILD", "COMPLETED"]
    assert "$ two\n" in record["logs"]


async def test_the_box_takes_the_image_and_the_size_of_the_project(
    cloud: FastAPI, build_client: Aws, builds_on: None, holder: Hold
) -> None:
    build_id = await start(build_client, "sized", buildspec(build=["true"]), "BUILD_GENERAL1_LARGE")
    box = BoxDriver()
    await runner(cloud, box, builds_pull_images=True).run(build_id)

    assert box.pulled == ["alpine:3.20"]
    spec = box.runs[0]
    assert spec.image == "alpine:3.20"
    assert spec.command == ("sleep", "86400")
    assert spec.memory_mb == ComputeSettings().builds_large_mb
    assert spec.cpus == 4.0


async def test_a_failed_command_ends_the_build_and_skips_the_rest(
    cloud: FastAPI, build_client: Aws, builds_on: None, holder: Hold
) -> None:
    build_id = await start(build_client, "fails", buildspec(install=["ok"], build=["bad", "never"]))
    box = BoxDriver()
    box.exit_codes = [0, 3]
    await runner(cloud, box).run(build_id)

    assert [c[-1] for c in box.commands] == ["ok", "bad"]
    record = await saved(cloud, build_id)
    assert record["status"] == "FAILED"
    assert "The command exited with code 3." in record["logs"]


async def test_a_stop_asked_before_a_command_stops_the_build(
    cloud: FastAPI, build_client: Aws, builds_on: None, holder: Hold
) -> None:
    build_id = await start(build_client, "stopped", buildspec(build=["never"]))
    stopped = await codebuild(build_client, "StopBuild", {"id": build_id})
    assert stopped.status_code == 200
    box = BoxDriver()
    await runner(cloud, box).run(build_id)

    assert box.commands == []
    assert (await saved(cloud, build_id))["status"] == "STOPPED"


async def test_a_build_past_its_deadline_times_out_before_its_next_command(
    cloud: FastAPI, build_client: Aws, builds_on: None, holder: Hold
) -> None:
    build_id = await start(build_client, "late", buildspec(build=["first", "second"]))
    clock = Clock()
    box = BoxDriver()

    async def jump() -> None:
        clock.now = 10_000_000.0

    box.on_execute = jump
    await runner(cloud, box, clock).run(build_id)

    assert len(box.commands) == 1
    assert (await saved(cloud, build_id))["status"] == "TIMED_OUT"


async def test_a_command_the_service_cuts_short_times_out(
    cloud: FastAPI, build_client: Aws, builds_on: None, holder: Hold
) -> None:
    build_id = await start(build_client, "cut", buildspec(build=["slow"]))
    box = BoxDriver()
    box.execute_error = "The command took too long to finish."
    await runner(cloud, box).run(build_id)
    assert (await saved(cloud, build_id))["status"] == "TIMED_OUT"


async def test_another_failure_of_a_command_is_a_fault(
    cloud: FastAPI, build_client: Aws, builds_on: None, holder: Hold
) -> None:
    build_id = await start(build_client, "broken", buildspec(build=["odd"]))
    box = BoxDriver()
    box.execute_error = "The box is gone."
    await runner(cloud, box).run(build_id)
    record = await saved(cloud, build_id)
    assert record["status"] == "FAULT"
    assert "The box is gone." in record["logs"]


async def test_a_box_that_will_not_start_is_a_fault(
    cloud: FastAPI, build_client: Aws, builds_on: None, holder: Hold
) -> None:
    build_id = await start(build_client, "no-box", buildspec(build=["true"]))
    box = BoxDriver()
    box.run_error = "No room for a box on this machine."
    await runner(cloud, box).run(build_id)

    record = await saved(cloud, build_id)
    assert record["status"] == "FAULT"
    assert "No room for a box" in record["logs"]
    assert box.removed == []


async def test_an_error_outside_the_commands_is_recorded_as_a_fault(
    cloud: FastAPI, build_client: Aws, builds_on: None, holder: Hold
) -> None:
    build_id = await start(build_client, "pull-broken", buildspec(build=["true"]))
    box = BoxDriver()
    box.pull_error = RuntimeError("the registry is down")
    await runner(cloud, box, builds_pull_images=True).run(build_id)
    assert (await saved(cloud, build_id))["status"] == "FAULT"


async def test_a_fault_that_cannot_be_recorded_does_not_escape(
    cloud: FastAPI,
    build_client: Aws,
    builds_on: None,
    holder: Hold,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    build_id = await start(build_client, "lost-fault", buildspec(build=["true"]))
    box = BoxDriver()
    box.pull_error = RuntimeError("down")
    executor = runner(cloud, box, builds_pull_images=True)

    async def refuse(_: str) -> None:
        raise RuntimeError("the database is down")

    monkeypatch.setattr(executor, "_finish_fault", refuse)
    await executor.run(build_id)


async def test_the_log_stops_at_the_limit_of_the_machine(
    cloud: FastAPI, build_client: Aws, builds_on: None, holder: Hold
) -> None:
    build_id = await start(build_client, "chatty", buildspec(build=["loud", "louder", "loudest"]))
    box = BoxDriver()
    box.output = "x" * 900
    await runner(cloud, box, builds_max_log_kb=1).run(build_id)

    logs = (await saved(cloud, build_id))["logs"]
    assert "[The log is cut here: it reached the limit of this machine.]" in logs
    assert len(logs) < 1024 + 100
    assert (await saved(cloud, build_id))["status"] == "SUCCEEDED"


async def test_a_box_that_will_not_stop_is_still_removed_and_the_build_succeeds(
    cloud: FastAPI, build_client: Aws, builds_on: None, holder: Hold
) -> None:
    build_id = await start(build_client, "stuck", buildspec(build=["true"]))
    box = BoxDriver()
    box.stop_error = "The box did not stop."
    await runner(cloud, box).run(build_id)

    assert box.removed == ["box-1"]
    assert (await saved(cloud, build_id))["status"] == "SUCCEEDED"


async def test_a_build_that_is_not_kept_is_not_run(cloud: FastAPI, builds_on: None) -> None:
    box = BoxDriver()
    await runner(cloud, box).run("nobody:0000")
    assert box.runs == []
    assert box.commands == []


async def test_the_builds_running_in_the_background_are_cancelled_on_close(
    cloud: FastAPI, build_client: Aws, builds_on: None, holder: Hold
) -> None:
    build_id = await start(build_client, "held", buildspec(build=["hang"]))
    box = BoxDriver()
    box.block = asyncio.Event()
    executor = runner(cloud, box)
    executor.start(build_id)
    await box.reached.wait()
    await executor.aclose()
    assert not executor._tasks


async def test_a_build_whose_record_is_removed_while_it_runs_is_not_saved(
    cloud: FastAPI, build_client: Aws, builds_on: None, holder: Hold
) -> None:
    build_id = await start(build_client, "vanished", buildspec(build=["gone"]))
    box = BoxDriver()

    async def remove_record() -> None:
        async with cloud.state.sessions.begin() as session:
            row = await session.scalar(select(CloudBuild).where(CloudBuild.build_id == build_id))
            assert row is not None
            await session.delete(row)

    box.on_execute = remove_record
    await runner(cloud, box).run(build_id)

    assert box.removed == ["box-1"]
    async with cloud.state.sessions.begin() as session:
        assert (
            await session.scalar(select(CloudBuild).where(CloudBuild.build_id == build_id)) is None
        )
