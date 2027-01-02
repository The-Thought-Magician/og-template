"""Azure Container Registry runs, through `azure_registry.answer` with the database: scheduleRun and
its refusals, the run on
the build runner's box (a fake driver, so no container starts), the cancel, the run list and change,
and the signed log
link. Only the ARM sign-in and the container driver are stubbed."""

import base64
import json
from collections.abc import Awaitable, Callable, Iterator, Sequence
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from typing import cast
from urllib.parse import urlsplit

import pytest
from fastapi import FastAPI
from starlette.responses import Response

from app.cloud.call import Call, Refused, Request
from app.cloud.compute import (
    azure_registry,
    azure_registry_calls,
    azure_registry_run_calls,
    azure_registry_runs,
)
from app.cloud.compute.settings_azure_registry import AzureRegistrySettings
from app.cloud.compute.tables_azure_registry_runs import CloudAcrRun
from app.cloud.containers import ContainerDriver, ContainerError
from app.cloud.containers.driver import ExecResult
from app.cloud.containers.errors import ContainerTimeout
from app.cloud.containers.spec import ContainerSpec
from app.config import Settings

SUB = "00000000-0000-4000-8000-000000000001"
BASE = f"/subscriptions/{SUB}/resourceGroups/rg1/providers/Microsoft.ContainerRegistry"
REG = f"{BASE}/registries/myreg1"
API = "api-version=2026-11-01"
TASK_API = "api-version=2019-04-01"
CLOCK = 1_800_000_000.0


def encode(text: str) -> str:
    return base64.b64encode(text.encode("utf-8")).decode("ascii")


class Queue:
    """Stands for the build runner at the door: it records the runs it is handed, and runs
    nothing."""

    def __init__(self) -> None:
        self.pks: list[int] = []

    def start(self, run_pk: int) -> None:
        self.pks.append(run_pk)


class FakeDriver:
    """A container driver with no container. Each call is recorded; the answers are the test's."""

    def __init__(
        self,
        codes: Sequence[int] = (),
        output: str = "out\n",
        fail_run: Exception | None = None,
        timeout_at: int | None = None,
        hook: Callable[[int], Awaitable[None]] | None = None,
    ) -> None:
        self.codes = list(codes)
        self.output = output
        self.fail_run = fail_run
        self.timeout_at = timeout_at
        self.hook = hook
        self.runs: list[ContainerSpec] = []
        self.execs: list[list[str]] = []
        self.stopped: list[str] = []
        self.removed: list[str] = []

    async def run(self, spec: ContainerSpec) -> SimpleNamespace:
        self.runs.append(spec)
        if self.fail_run is not None:
            raise self.fail_run
        return SimpleNamespace(id="box-1")

    async def execute(self, ref: str, command: Sequence[str], timeout_s: int = 60) -> ExecResult:
        self.execs.append(list(command))
        if self.hook is not None:
            await self.hook(len(self.execs))
        if self.timeout_at == len(self.execs):
            raise ContainerTimeout("The step ran past its time limit.")
        code = self.codes[len(self.execs) - 1] if len(self.execs) <= len(self.codes) else 0
        return ExecResult(exit_code=code, output=self.output)

    async def stop(self, ref: str, grace_s: int = 10) -> None:
        self.stopped.append(ref)

    async def remove(self, ref: str) -> None:
        self.removed.append(ref)


@pytest.fixture
def queue(monkeypatch: pytest.MonkeyPatch) -> Iterator[Queue]:
    """Runs on, with a fake build runner at the door, and a caller whose key may use the names that
    start with `myreg`."""
    azure_registry_calls.use_settings(
        AzureRegistrySettings(
            cloud_azure_registry=True,
            cloud_azure_registry_runs=True,
            cloud_azure_registry_tasks_max=5,
        )
    )
    line = Queue()
    azure_registry_runs.use_runner(cast(azure_registry_runs.RunRunner, line))

    async def caller(call: Call) -> SimpleNamespace:
        return SimpleNamespace(key_id="test-key", registry_prefix="myreg")

    monkeypatch.setattr(azure_registry, "arm_caller", caller)
    yield line
    azure_registry_runs.use_runner(None)
    azure_registry_calls.use_settings(None)


async def send(
    cloud: FastAPI,
    settings: Settings,
    method: str,
    path: str,
    body: dict | None = None,
    query: str = TASK_API,
    now: datetime | None = None,
) -> Response:
    raw = b"" if body is None else json.dumps(body).encode()
    request = Request(
        method=method, raw_path=path, query=query, headers={}, body=raw, request_id="req-1"
    )
    async with cloud.state.sessions.begin() as session:
        call = Call(
            request, session, settings, now or datetime.now(UTC), cloud.state.sessions, None
        )
        return await azure_registry.answer(call)


def json_of(response: Response) -> dict:
    return json.loads(bytes(response.body))


def text_of(response: Response) -> str:
    return bytes(response.body).decode()


def make_runner(cloud: FastAPI, driver: FakeDriver) -> azure_registry_runs.RunRunner:
    async def no_sleep(_seconds: float) -> None:
        return None

    return azure_registry_runs.RunRunner(
        cloud.state.sessions,
        cast(ContainerDriver, driver),
        AzureRegistrySettings(),
        clock=lambda: CLOCK,
        sleep=no_sleep,
    )


async def make_registry_with_task(
    cloud: FastAPI, settings: Settings, text: str, status: str = "Enabled"
) -> None:
    response = await send(cloud, settings, "PUT", REG, {"location": "eastus"}, query=API)
    assert response.status_code == 201
    step = {"type": "EncodedTask", "encodedTaskContent": encode(text)}
    made = await send(
        cloud,
        settings,
        "PUT",
        f"{REG}/tasks/build1",
        {"location": "eastus", "step": step, "status": status},
    )
    assert made.status_code == 201


def log_link_parts(link: str) -> tuple[str, str]:
    parts = urlsplit(link)
    return parts.path, parts.query


async def test_a_task_run_goes_through_the_box_and_keeps_its_log(
    cloud: FastAPI, cloud_settings: Settings, queue: Queue
) -> None:
    await make_registry_with_task(
        cloud, cloud_settings, "steps:\n  - cmd: echo one\n  - cmd: echo two\n"
    )
    run = json_of(
        await send(
            cloud,
            cloud_settings,
            "POST",
            f"{REG}/scheduleRun",
            {
                "type": "TaskRunRequest",
                "taskName": "build1",
                "values": [{"name": "image", "value": "x:1"}],
            },
        )
    )
    assert run["status"] == "Queued" and run["task"] == "build1" and run["runType"] == "QuickRun"
    assert len(queue.pks) == 1
    driver = FakeDriver(codes=(0, 0), output="hello\n")
    await make_runner(cloud, driver).run(queue.pks[0])
    assert driver.runs[0].env == {"IMAGE": "x:1"}
    assert driver.execs == [["sh", "-c", "echo one"], ["sh", "-c", "echo two"]]
    assert driver.stopped == ["box-1"] and driver.removed == ["box-1"]
    done = json_of(await send(cloud, cloud_settings, "GET", f"{REG}/runs/{run['runId']}"))
    assert done["status"] == "Succeeded" and done["finishTime"] is not None
    link = json_of(
        await send(cloud, cloud_settings, "POST", f"{REG}/runs/{run['runId']}/listLogSasUrl")
    )["logLink"]
    path, query = log_link_parts(link)
    text = text_of(await send(cloud, cloud_settings, "GET", path, query=query))
    assert "Step 1/2: echo one" in text and "Step 2/2: echo two" in text
    assert text.count("exited with code 0") == 2


async def test_a_failed_step_ends_the_run_and_keeps_the_rest_undone(
    cloud: FastAPI, cloud_settings: Settings, queue: Queue
) -> None:
    await make_registry_with_task(
        cloud, cloud_settings, "steps:\n  - cmd: a\n  - cmd: b\n  - cmd: c\n"
    )
    run = await send(
        cloud,
        cloud_settings,
        "POST",
        f"{REG}/scheduleRun",
        {"type": "TaskRunRequest", "taskName": "build1"},
    )
    driver = FakeDriver(codes=(0, 3, 0))
    await make_runner(cloud, driver).run(queue.pks[0])
    assert len(driver.execs) == 2
    got = json_of(await send(cloud, cloud_settings, "GET", f"{REG}/runs/{json_of(run)['runId']}"))
    assert got["status"] == "Failed" and got["runErrorMessage"] == "A step of the run failed."


async def test_a_step_past_its_time_limit_ends_the_run_as_timeout(
    cloud: FastAPI, cloud_settings: Settings, queue: Queue
) -> None:
    await make_registry_with_task(cloud, cloud_settings, "steps:\n  - cmd: slow\n")
    run = json_of(
        await send(
            cloud,
            cloud_settings,
            "POST",
            f"{REG}/scheduleRun",
            {"type": "TaskRunRequest", "taskName": "build1"},
        )
    )
    await make_runner(cloud, FakeDriver(timeout_at=1)).run(queue.pks[0])
    got = json_of(await send(cloud, cloud_settings, "GET", f"{REG}/runs/{run['runId']}"))
    assert got["status"] == "Timeout"


async def test_a_box_that_cannot_start_fails_the_run_with_its_message(
    cloud: FastAPI, cloud_settings: Settings, queue: Queue
) -> None:
    await make_registry_with_task(cloud, cloud_settings, "steps:\n  - cmd: a\n")
    run = json_of(
        await send(
            cloud,
            cloud_settings,
            "POST",
            f"{REG}/scheduleRun",
            {"type": "TaskRunRequest", "taskName": "build1"},
        )
    )
    await make_runner(
        cloud, FakeDriver(fail_run=ContainerError("The container service is not running."))
    ).run(queue.pks[0])
    got = json_of(await send(cloud, cloud_settings, "GET", f"{REG}/runs/{run['runId']}"))
    assert got["status"] == "Failed"
    link = json_of(
        await send(cloud, cloud_settings, "POST", f"{REG}/runs/{run['runId']}/listLogSasUrl")
    )["logLink"]
    path, query = log_link_parts(link)
    text = text_of(await send(cloud, cloud_settings, "GET", path, query=query))
    assert "The container service is not running." in text


async def test_an_encoded_run_takes_its_steps_from_the_request(
    cloud: FastAPI, cloud_settings: Settings, queue: Queue
) -> None:
    await make_registry_with_task(cloud, cloud_settings, "steps:\n  - cmd: echo a\n")
    body = {
        "type": "EncodedTaskRunRequest",
        "encodedTaskContent": encode("steps:\n  - cmd: echo only\n"),
        "timeout": 120,
        "platform": {"os": "Linux"},
        "agentConfiguration": {"cpu": 1},
    }
    run = json_of(await send(cloud, cloud_settings, "POST", f"{REG}/scheduleRun", body))
    assert run["task"] is None
    driver = FakeDriver(codes=(0,))
    await make_runner(cloud, driver).run(queue.pks[0])
    assert driver.execs == [["sh", "-c", "echo only"]]


async def test_a_queued_run_canceled_never_reaches_the_box(
    cloud: FastAPI, cloud_settings: Settings, queue: Queue
) -> None:
    await make_registry_with_task(cloud, cloud_settings, "steps:\n  - cmd: a\n")
    run = json_of(
        await send(
            cloud,
            cloud_settings,
            "POST",
            f"{REG}/scheduleRun",
            {"type": "TaskRunRequest", "taskName": "build1"},
        )
    )
    assert (
        await send(cloud, cloud_settings, "POST", f"{REG}/runs/{run['runId']}/cancel")
    ).status_code == 200
    driver = FakeDriver()
    await make_runner(cloud, driver).run(queue.pks[0])
    assert driver.runs == []
    assert (
        json_of(await send(cloud, cloud_settings, "GET", f"{REG}/runs/{run['runId']}"))["status"]
        == "Canceled"
    )


async def test_a_running_run_canceled_stops_before_its_next_step(
    cloud: FastAPI, cloud_settings: Settings, queue: Queue
) -> None:
    await make_registry_with_task(cloud, cloud_settings, "steps:\n  - cmd: a\n  - cmd: b\n")
    run = json_of(
        await send(
            cloud,
            cloud_settings,
            "POST",
            f"{REG}/scheduleRun",
            {"type": "TaskRunRequest", "taskName": "build1"},
        )
    )
    pk = queue.pks[0]

    async def ask_to_cancel(step: int) -> None:
        if step == 1:
            async with cloud.state.sessions.begin() as session:
                (await session.get(CloudAcrRun, pk)).cancel_requested = True

    driver = FakeDriver(hook=ask_to_cancel)
    await make_runner(cloud, driver).run(pk)
    assert len(driver.execs) == 1
    got = json_of(await send(cloud, cloud_settings, "GET", f"{REG}/runs/{run['runId']}"))
    assert got["status"] == "Canceled"
    link = json_of(
        await send(cloud, cloud_settings, "POST", f"{REG}/runs/{run['runId']}/listLogSasUrl")
    )["logLink"]
    path, query = log_link_parts(link)
    assert "canceled before this step" in text_of(
        await send(cloud, cloud_settings, "GET", path, query=query)
    )


async def test_a_run_that_has_finished_cannot_be_canceled(
    cloud: FastAPI, cloud_settings: Settings, queue: Queue
) -> None:
    await make_registry_with_task(cloud, cloud_settings, "steps:\n  - cmd: a\n")
    run = json_of(
        await send(
            cloud,
            cloud_settings,
            "POST",
            f"{REG}/scheduleRun",
            {"type": "TaskRunRequest", "taskName": "build1"},
        )
    )
    await make_runner(cloud, FakeDriver(codes=(0,))).run(queue.pks[0])
    with pytest.raises(Refused) as refused:
        await send(cloud, cloud_settings, "POST", f"{REG}/runs/{run['runId']}/cancel")
    assert refused.value.status == 400


@pytest.mark.parametrize(
    "body",
    [
        {
            "type": "DockerBuildRequest",
            "imageNames": ["x:1"],
            "sourceLocation": "https://example.invalid/r.git",
        },
        {"type": "FileTaskRunRequest", "taskFilePath": "a.yaml"},
        {"type": "SomethingElse"},
        {
            "type": "TaskRunRequest",
            "taskName": "build1",
            "sourceLocation": "https://example.invalid/r.git",
        },
        {"type": "TaskRunRequest", "taskName": "build1", "isArchiveEnabled": True},
        {
            "type": "TaskRunRequest",
            "taskName": "build1",
            "credentials": {"customRegistries": {"x": {}}},
        },
        {"type": "TaskRunRequest", "taskName": "build1", "platform": {"os": "Linux"}},
        {"type": "TaskRunRequest"},
        {"type": "TaskRunRequest", "taskName": "build1", "values": [{"name": "bad name"}]},
        {
            "type": "EncodedTaskRunRequest",
            "encodedTaskContent": encode("steps:\n  - cmd: a\n"),
            "encodedValuesContent": "x",
        },
        {"type": "EncodedTaskRunRequest", "encodedTaskContent": "!!"},
        {
            "type": "EncodedTaskRunRequest",
            "encodedTaskContent": encode("steps:\n  - cmd: a\n"),
            "platform": {"os": "Windows"},
        },
        {
            "type": "EncodedTaskRunRequest",
            "encodedTaskContent": encode("steps:\n  - cmd: a\n"),
            "agentConfiguration": {"cpu": 2},
        },
        {
            "type": "EncodedTaskRunRequest",
            "encodedTaskContent": encode("steps:\n  - cmd: a\n"),
            "timeout": 999999,
        },
        {
            "type": "EncodedTaskRunRequest",
            "encodedTaskContent": encode("steps:\n  - cmd: a\n"),
            "bogus": 1,
        },
        {
            "type": "EncodedTaskRunRequest",
            "encodedTaskContent": encode("steps:\n  - cmd: a\n"),
            "isArchiveEnabled": True,
        },
    ],
)
async def test_a_run_this_machine_cannot_run_is_refused_before_it_is_queued(
    cloud: FastAPI, cloud_settings: Settings, queue: Queue, body: dict
) -> None:
    await make_registry_with_task(cloud, cloud_settings, "steps:\n  - cmd: a\n")
    with pytest.raises(Refused) as refused:
        await send(cloud, cloud_settings, "POST", f"{REG}/scheduleRun", body)
    assert refused.value.status == 400
    assert queue.pks == []


async def test_a_run_of_a_task_that_is_not_there_or_is_disabled_is_refused(
    cloud: FastAPI, cloud_settings: Settings, queue: Queue
) -> None:
    await make_registry_with_task(cloud, cloud_settings, "steps:\n  - cmd: a\n", status="Disabled")
    with pytest.raises(Refused) as disabled:
        await send(
            cloud,
            cloud_settings,
            "POST",
            f"{REG}/scheduleRun",
            {"type": "TaskRunRequest", "taskName": "build1"},
        )
    assert disabled.value.status == 400
    with pytest.raises(Refused) as missing:
        await send(
            cloud,
            cloud_settings,
            "POST",
            f"{REG}/scheduleRun",
            {"type": "TaskRunRequest", "taskName": "nothere"},
        )
    assert missing.value.status == 404
    assert queue.pks == []


async def test_the_run_quota_refuses_a_run_over_the_count(
    cloud: FastAPI, cloud_settings: Settings, queue: Queue
) -> None:
    await make_registry_with_task(cloud, cloud_settings, "steps:\n  - cmd: a\n")
    cfg = AzureRegistrySettings(
        cloud_azure_registry=True, cloud_azure_registry_runs=True, cloud_azure_registry_runs_max=1
    )
    azure_registry_calls.use_settings(cfg)
    await send(
        cloud,
        cloud_settings,
        "POST",
        f"{REG}/scheduleRun",
        {"type": "TaskRunRequest", "taskName": "build1"},
    )
    with pytest.raises(Refused) as refused:
        await send(
            cloud,
            cloud_settings,
            "POST",
            f"{REG}/scheduleRun",
            {"type": "TaskRunRequest", "taskName": "build1"},
        )
    assert refused.value.code == "QuotaExceeded" and refused.value.status == 409


async def test_runs_are_refused_while_they_are_off_or_no_box_is_set(
    cloud: FastAPI, cloud_settings: Settings, queue: Queue
) -> None:
    await make_registry_with_task(cloud, cloud_settings, "steps:\n  - cmd: a\n")
    azure_registry_calls.use_settings(
        AzureRegistrySettings(cloud_azure_registry=True, cloud_azure_registry_runs=False)
    )
    with pytest.raises(Refused) as off:
        await send(
            cloud,
            cloud_settings,
            "POST",
            f"{REG}/scheduleRun",
            {"type": "TaskRunRequest", "taskName": "build1"},
        )
    assert off.value.code == "ServiceUnavailable"
    azure_registry_calls.use_settings(
        AzureRegistrySettings(cloud_azure_registry=True, cloud_azure_registry_runs=True)
    )
    azure_registry_runs.use_runner(None)
    with pytest.raises(Refused) as no_box:
        await send(
            cloud,
            cloud_settings,
            "POST",
            f"{REG}/scheduleRun",
            {"type": "TaskRunRequest", "taskName": "build1"},
        )
    assert no_box.value.code == "ServiceUnavailable"


async def test_the_run_list_read_and_change(
    cloud: FastAPI, cloud_settings: Settings, queue: Queue
) -> None:
    await make_registry_with_task(cloud, cloud_settings, "steps:\n  - cmd: a\n")
    run = json_of(
        await send(
            cloud,
            cloud_settings,
            "POST",
            f"{REG}/scheduleRun",
            {"type": "TaskRunRequest", "taskName": "build1"},
        )
    )
    listed = json_of(await send(cloud, cloud_settings, "GET", f"{REG}/runs"))
    assert [item["runId"] for item in listed["value"]] == [run["runId"]]
    assert (
        json_of(await send(cloud, cloud_settings, "GET", f"{REG}/runs/{run['runId']}"))["status"]
        == "Queued"
    )
    changed = await send(
        cloud, cloud_settings, "PATCH", f"{REG}/runs/{run['runId']}", {"isArchiveEnabled": False}
    )
    assert changed.status_code == 200


@pytest.mark.parametrize(
    "path,body,query",
    [
        ("/runs", None, TASK_API + "&$filter=status"),
        ("/runs", None, TASK_API + "&$top=1"),
        ("/runs/RUNID", {"isArchiveEnabled": True}, TASK_API),
        ("/runs/RUNID", {"bogus": 1}, TASK_API),
    ],
)
async def test_a_run_list_or_change_this_machine_does_not_build_is_refused(
    cloud: FastAPI, cloud_settings: Settings, queue: Queue, path: str, body: dict, query: str
) -> None:
    await make_registry_with_task(cloud, cloud_settings, "steps:\n  - cmd: a\n")
    run = json_of(
        await send(
            cloud,
            cloud_settings,
            "POST",
            f"{REG}/scheduleRun",
            {"type": "TaskRunRequest", "taskName": "build1"},
        )
    )
    with pytest.raises(Refused) as refused:
        await send(
            cloud,
            cloud_settings,
            "PATCH" if body is not None else "GET",
            REG + path.replace("RUNID", run["runId"]),
            body,
            query=query,
        )
    assert refused.value.status == 400


async def test_an_unknown_run_and_an_unknown_run_call_are_refused(
    cloud: FastAPI, cloud_settings: Settings, queue: Queue
) -> None:
    await make_registry_with_task(cloud, cloud_settings, "steps:\n  - cmd: a\n")
    with pytest.raises(Refused) as missing:
        await send(cloud, cloud_settings, "GET", f"{REG}/runs/cr0000000000")
    assert missing.value.status == 404
    with pytest.raises(Refused) as other:
        await send(cloud, cloud_settings, "POST", f"{REG}/runs/cr0000000000/restart")
    assert other.value.code == "NotSupported"


async def test_a_log_link_with_a_bad_or_old_signature_is_refused(
    cloud: FastAPI, cloud_settings: Settings, queue: Queue
) -> None:
    await make_registry_with_task(cloud, cloud_settings, "steps:\n  - cmd: a\n")
    run = json_of(
        await send(
            cloud,
            cloud_settings,
            "POST",
            f"{REG}/scheduleRun",
            {"type": "TaskRunRequest", "taskName": "build1"},
        )
    )
    link = json_of(
        await send(cloud, cloud_settings, "POST", f"{REG}/runs/{run['runId']}/listLogSasUrl")
    )["logLink"]
    path, query = log_link_parts(link)
    tampered = query[:-1] + ("0" if query[-1] != "0" else "1")
    for bad_query, now in (
        (tampered, None),
        ("se=1&sig=x", None),
        ("se=x&sig=y", None),
        (query, datetime.now(UTC) + timedelta(hours=2)),
        ("", None),
    ):
        with pytest.raises(Refused) as refused:
            await send(cloud, cloud_settings, "GET", path, query=bad_query, now=now)
        assert refused.value.status == 403


async def test_a_log_link_for_a_run_that_is_not_there_is_not_found(
    cloud: FastAPI, cloud_settings: Settings, queue: Queue
) -> None:
    await make_registry_with_task(cloud, cloud_settings, "steps:\n  - cmd: a\n")
    expires = int(datetime.now(UTC).timestamp()) + 600
    path = f"{REG}/runs/cr0000000000/logs"
    sig = azure_registry_run_calls._sign(path, expires)
    with pytest.raises(Refused) as refused:
        await send(cloud, cloud_settings, "GET", path, query=f"se={expires}&sig={sig}")
    assert refused.value.status == 404
