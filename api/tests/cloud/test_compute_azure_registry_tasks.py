"""Azure Container Registry tasks, through `azure_registry.answer` with the database: the task
calls, each refusal of a
task, the versions the calls take, and the quota. Only the ARM sign-in is stubbed; no container is
started."""

import base64
import json
from collections.abc import Iterator
from datetime import UTC, datetime
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from starlette.responses import Response

from app.cloud.call import Call, Refused, Request
from app.cloud.compute import azure_registry, azure_registry_calls
from app.cloud.compute.settings_azure_registry import AzureRegistrySettings
from app.config import Settings

SUB = "00000000-0000-4000-8000-000000000001"
BASE = f"/subscriptions/{SUB}/resourceGroups/rg1/providers/Microsoft.ContainerRegistry"
REG = f"{BASE}/registries/myreg1"
API = "api-version=2026-11-01"
TASK_API = "api-version=2019-04-01"


def encode(text: str) -> str:
    return base64.b64encode(text.encode("utf-8")).decode("ascii")


def encoded_step(text: str = "steps:\n  - cmd: echo hi\n", **extra: object) -> dict:
    return {"type": "EncodedTask", "encodedTaskContent": encode(text), **extra}


def task_body(**extra: object) -> dict:
    body = {"location": "eastus", "step": encoded_step()}
    body.update(extra)
    return body


@pytest.fixture
def on(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """The service and runs on, and a caller whose key may use the names that start with `myreg`."""
    azure_registry_calls.use_settings(
        AzureRegistrySettings(
            cloud_azure_registry=True,
            cloud_azure_registry_runs=True,
            cloud_azure_registry_tasks_max=2,
        )
    )

    async def caller(call: Call) -> SimpleNamespace:
        return SimpleNamespace(key_id="test-key", registry_prefix="myreg")

    monkeypatch.setattr(azure_registry, "arm_caller", caller)
    yield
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
    """One call through the module's own door, in one transaction. A refusal is raised as
    `Refused`."""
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


async def make_registry(cloud: FastAPI, settings: Settings) -> None:
    response = await send(cloud, settings, "PUT", REG, {"location": "eastus"}, query=API)
    assert response.status_code == 201


async def test_a_task_is_made_read_listed_changed_and_deleted(
    cloud: FastAPI, cloud_settings: Settings, on: None
) -> None:
    await make_registry(cloud, cloud_settings)
    created = await send(cloud, cloud_settings, "PUT", f"{REG}/tasks/build1", task_body())
    assert created.status_code == 201
    got = json_of(await send(cloud, cloud_settings, "GET", f"{REG}/tasks/build1"))
    assert got["name"] == "build1" and got["status"] == "Enabled"
    assert got["platform"] == {"os": "Linux", "architecture": "amd64"}
    assert got["timeout"] == 3600
    assert got["step"]["type"] == "EncodedTask"
    listed = json_of(await send(cloud, cloud_settings, "GET", f"{REG}/tasks"))
    assert [item["name"] for item in listed["value"]] == ["build1"]
    changed = await send(
        cloud, cloud_settings, "PATCH", f"{REG}/tasks/build1", {"status": "Disabled"}
    )
    assert changed.status_code == 200 and json_of(changed)["status"] == "Disabled"
    again = await send(cloud, cloud_settings, "PUT", f"{REG}/tasks/build1", task_body(timeout=120))
    assert again.status_code == 200 and json_of(again)["timeout"] == 120
    deleted = await send(cloud, cloud_settings, "DELETE", f"{REG}/tasks/build1")
    assert deleted.status_code == 200
    with pytest.raises(Refused) as refused:
        await send(cloud, cloud_settings, "GET", f"{REG}/tasks/build1")
    assert refused.value.status == 404


async def test_the_details_call_gives_the_task(
    cloud: FastAPI, cloud_settings: Settings, on: None
) -> None:
    await make_registry(cloud, cloud_settings)
    await send(cloud, cloud_settings, "PUT", f"{REG}/tasks/build1", task_body())
    details = await send(cloud, cloud_settings, "POST", f"{REG}/tasks/build1/listDetails")
    assert json_of(details)["name"] == "build1"


async def test_the_task_calls_take_the_2019_version_and_the_2026_one(
    cloud: FastAPI, cloud_settings: Settings, on: None
) -> None:
    await make_registry(cloud, cloud_settings)
    assert (await send(cloud, cloud_settings, "GET", f"{REG}/tasks", query=API)).status_code == 200
    assert (
        await send(cloud, cloud_settings, "GET", f"{REG}/tasks", query=TASK_API)
    ).status_code == 200
    with pytest.raises(Refused) as refused:
        await send(cloud, cloud_settings, "GET", f"{REG}/tasks", query="api-version=2000-01-01")
    assert refused.value.status == 400


async def test_a_registry_call_keeps_the_2026_version_only(
    cloud: FastAPI, cloud_settings: Settings, on: None
) -> None:
    with pytest.raises(Refused) as refused:
        await send(cloud, cloud_settings, "GET", REG, query=TASK_API)
    assert refused.value.status == 400


async def test_a_task_that_cannot_run_here_is_refused_at_once(
    cloud: FastAPI, cloud_settings: Settings, on: None
) -> None:
    await make_registry(cloud, cloud_settings)
    bodies = [
        {
            "location": "eastus",
            "step": {"type": "Docker", "dockerFilePath": "Dockerfile", "imageNames": ["x:1"]},
        },
        {"location": "eastus", "step": {"type": "FileTask", "taskFilePath": "a.yaml"}},
        {"location": "eastus", "step": {"type": "Other"}},
        {"location": "eastus"},
        task_body(step=encoded_step(contextPath="https://example.invalid/repo.git")),
        task_body(step=encoded_step(contextAccessToken="token")),
        task_body(step=encoded_step(baseImageDependencies=[{"type": "Runtime"}])),
        task_body(step=encoded_step(values=[{"name": "a", "value": "b"}])),
        task_body(step=encoded_step("version: v1.1.0\n")),
        task_body(step=encoded_step("steps:\n  - build: -t x .\n")),
        task_body(step={"type": "EncodedTask", "encodedTaskContent": "!!"}),
        task_body(trigger={"timerTriggers": [{"schedule": "0 0 * * *", "name": "t"}]}),
        task_body(trigger={"sourceTriggers": [{"name": "s"}]}),
        task_body(identity={"type": "SystemAssigned"}),
        task_body(credentials={"customRegistries": {"other.example": {}}}),
        task_body(platform={"os": "Windows"}),
        task_body(platform={"architecture": "arm64"}),
        task_body(agentConfiguration={"cpu": 2}),
        task_body(timeout=3601),
        task_body(status="Maybe"),
        task_body(location="westus"),
        task_body(bogus=1),
    ]
    for body in bodies:
        with pytest.raises(Refused) as refused:
            await send(cloud, cloud_settings, "PUT", f"{REG}/tasks/build1", body)
        assert refused.value.status == 400
    listed = json_of(await send(cloud, cloud_settings, "GET", f"{REG}/tasks"))
    assert listed["value"] == []


@pytest.mark.parametrize("name", ["bad-name", "a" * 51])
async def test_a_task_name_outside_the_rule_is_refused(
    cloud: FastAPI, cloud_settings: Settings, on: None, name: str
) -> None:
    await make_registry(cloud, cloud_settings)
    with pytest.raises(Refused) as refused:
        await send(cloud, cloud_settings, "PUT", f"{REG}/tasks/{name}", task_body())
    assert refused.value.status == 400


async def test_the_task_quota_refuses_a_task_over_the_count(
    cloud: FastAPI, cloud_settings: Settings, on: None
) -> None:
    await make_registry(cloud, cloud_settings)
    await send(cloud, cloud_settings, "PUT", f"{REG}/tasks/build1", task_body())
    await send(cloud, cloud_settings, "PUT", f"{REG}/tasks/build2", task_body())
    with pytest.raises(Refused) as refused:
        await send(cloud, cloud_settings, "PUT", f"{REG}/tasks/build3", task_body())
    assert refused.value.code == "QuotaExceeded" and refused.value.status == 409


async def test_a_details_call_with_a_body_is_refused(
    cloud: FastAPI, cloud_settings: Settings, on: None
) -> None:
    await make_registry(cloud, cloud_settings)
    await send(cloud, cloud_settings, "PUT", f"{REG}/tasks/build1", task_body())
    with pytest.raises(Refused) as refused:
        await send(cloud, cloud_settings, "POST", f"{REG}/tasks/build1/listDetails", {"x": 1})
    assert refused.value.status == 400


async def test_an_unknown_task_or_call_is_refused(
    cloud: FastAPI, cloud_settings: Settings, on: None
) -> None:
    await make_registry(cloud, cloud_settings)
    with pytest.raises(Refused) as missing:
        await send(cloud, cloud_settings, "GET", f"{REG}/tasks/nothere")
    assert missing.value.status == 404
    with pytest.raises(Refused) as other:
        await send(cloud, cloud_settings, "PUT", f"{REG}/tasks/build1/bogus", task_body())
    assert other.value.code == "NotSupported"
    with pytest.raises(Refused) as wrong:
        await send(cloud, cloud_settings, "DELETE", f"{REG}/tasks")
    assert wrong.value.status == 400


async def test_a_task_of_a_registry_that_is_not_there_is_refused(
    cloud: FastAPI, cloud_settings: Settings, on: None
) -> None:
    with pytest.raises(Refused) as refused:
        await send(cloud, cloud_settings, "GET", f"{BASE}/registries/myreg9/tasks")
    assert refused.value.status == 404


async def test_with_the_service_off_a_task_call_is_refused(
    cloud: FastAPI, cloud_settings: Settings
) -> None:
    azure_registry_calls.use_settings(AzureRegistrySettings(cloud_azure_registry=False))
    try:
        with pytest.raises(Refused) as refused:
            await send(cloud, cloud_settings, "GET", f"{REG}/tasks")
        assert refused.value.code == "ServiceUnavailable"
    finally:
        azure_registry_calls.use_settings(None)
