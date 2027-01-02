"""CodeBuild's build calls over HTTP: start, retry, read, list, stop and delete. The runner is a
recorder that keeps each build as running, so no box runs. The key may use every project name, so it
is made with `function_prefix` set to "".
"""

import json
from collections.abc import AsyncIterator, Iterator
from datetime import UTC, datetime
from typing import Any, cast

import pytest
from fastapi import FastAPI
from sqlalchemy import select

from app.cloud.auth import add_key
from app.cloud.compute.amazon_functions_common import use_settings
from app.cloud.compute.amazon_functions_execute import Executor, set_executor
from app.cloud.compute.settings_compute import ComputeSettings
from app.cloud.compute.tables_compute import CloudBuild
from app.cloud.containers import ContainerDriver

from .conftest import SECRET, Aws

TARGET = "application/x-amz-json-1.1"
SPEC = json.dumps({"version": "0.2", "phases": {"build": {"commands": ["echo hi"]}}})


class Recorder(Executor):
    """Keeps a started build as running, and remembers it."""

    def __init__(self, cloud: FastAPI) -> None:
        super().__init__(cloud.state.sessions, cast(ContainerDriver, None), ComputeSettings())
        self.held: list[str] = []

    def start(self, build_id: str) -> None:
        self.held.append(build_id)


@pytest.fixture
def builds_on() -> Iterator[None]:
    use_settings(ComputeSettings.model_validate({"builds_enabled": True}))
    yield None
    use_settings(None)


@pytest.fixture
def recorder(cloud: FastAPI) -> Iterator[Recorder]:
    runner = Recorder(cloud)
    set_executor(runner)
    yield runner
    set_executor(None)


@pytest.fixture
async def client(aws: Aws, cloud: FastAPI) -> AsyncIterator[Aws]:
    async with cloud.state.sessions.begin() as session:
        await add_key(
            session, SECRET, None, None, "calls-cb", "calls-cb-secret", function_prefix=""
        )
    yield Aws(aws.http, "calls-cb", "calls-cb-secret")


async def codebuild(client: Aws, operation: str, body: dict[str, Any]) -> Any:
    headers = {"content-type": TARGET, "x-amz-target": f"CodeBuild_20161006.{operation}"}
    return await client.send("POST", "/", json.dumps(body).encode(), headers, "codebuild")


async def project(client: Aws, name: str, **extra: Any) -> None:
    body: dict[str, Any] = {
        "name": name,
        "source": {"type": "NO_SOURCE", "buildspec": SPEC},
        "artifacts": {"type": "NO_ARTIFACTS"},
        "environment": {
            "type": "LINUX_CONTAINER",
            "image": "alpine:3.20",
            "computeType": "BUILD_GENERAL1_SMALL",
        },
        "serviceRole": "arn:aws:iam::000000000000:role/build",
    }
    made = await codebuild(client, "CreateProject", body | extra)
    assert made.status_code == 200, made.text


async def start(client: Aws, name: str, **extra: Any) -> dict[str, Any]:
    started = await codebuild(client, "StartBuild", {"projectName": name} | extra)
    assert started.status_code == 200, started.text
    return dict(started.json()["build"])


async def set_status(cloud: FastAPI, build_id: str, status: str) -> None:
    async with cloud.state.sessions.begin() as session:
        row = await session.scalar(select(CloudBuild).where(CloudBuild.build_id == build_id))
        assert row is not None
        row.status = status
        row.ended_at = datetime.now(UTC)


async def test_a_build_is_started_and_its_token_gives_the_same_one(
    client: Aws, builds_on: None, recorder: Recorder
) -> None:
    await project(client, "start-one")
    first = await start(client, "start-one", idempotencyToken="t-1")
    again = await start(client, "start-one", idempotencyToken="t-1")
    assert first["id"] == again["id"]
    assert first["buildStatus"] == "IN_PROGRESS"
    assert first["buildNumber"] == 1
    assert recorder.held == [first["id"]]


async def test_a_start_needs_a_project_the_key_may_use(
    cloud: FastAPI, aws: Aws, client: Aws, builds_on: None, recorder: Recorder
) -> None:
    missing = await codebuild(client, "StartBuild", {"projectName": "nothing"})
    assert missing.status_code == 400
    assert missing.json()["__type"] == "ResourceNotFoundException"
    no_name = await codebuild(client, "StartBuild", {})
    assert no_name.json()["__type"] == "InvalidInputException"

    await project(client, "only-mine")
    async with cloud.state.sessions.begin() as session:
        await add_key(
            session, SECRET, None, None, "app-cb", "app-cb-secret", function_prefix="app-"
        )
    limited = Aws(aws.http, "app-cb", "app-cb-secret")
    denied = await codebuild(limited, "StartBuild", {"projectName": "only-mine"})
    assert denied.json()["__type"] == "AccessDeniedException"


@pytest.mark.parametrize(
    "extra",
    [
        {"timeoutInMinutesOverride": 4},
        {"timeoutInMinutesOverride": 121},
        {"timeoutInMinutesOverride": True},
        {"environmentVariablesOverride": [{"name": "A", "value": "1", "type": "SECRETS_MANAGER"}]},
        {"environmentVariablesOverride": ["not-a-dict"]},
        {"fleetOverride": {"fleetArn": "x"}},
    ],
)
async def test_a_start_override_the_machine_does_not_take_is_refused(
    client: Aws, builds_on: None, recorder: Recorder, extra: dict[str, Any]
) -> None:
    await project(client, "override-one")
    refused = await codebuild(client, "StartBuild", {"projectName": "override-one"} | extra)
    assert refused.status_code == 400, extra


async def test_a_start_takes_a_timeout_and_plain_variables_for_one_build(
    client: Aws, builds_on: None, recorder: Recorder
) -> None:
    await project(client, "override-two")
    built = await start(
        client,
        "override-two",
        timeoutInMinutesOverride=30,
        environmentVariablesOverride=[{"name": "MODE", "value": "fast"}],
    )
    assert built["timeoutInMinutes"] == 30
    assert built["environment"]["environmentVariables"] == [
        {"name": "MODE", "value": "fast", "type": "PLAINTEXT"}
    ]


async def test_a_machine_that_is_full_refuses_a_start(
    client: Aws, builds_on: None, recorder: Recorder
) -> None:
    use_settings(ComputeSettings.model_validate({"builds_enabled": True, "builds_max_running": 1}))
    try:
        await project(client, "full-one")
        await start(client, "full-one")
        refused = await codebuild(client, "StartBuild", {"projectName": "full-one"})
    finally:
        use_settings(ComputeSettings.model_validate({"builds_enabled": True}))
    assert refused.json()["__type"] == "AccountLimitExceededException"


async def test_a_project_at_its_own_limit_refuses_a_start(
    client: Aws, builds_on: None, recorder: Recorder
) -> None:
    await project(client, "limited-one", concurrentBuildLimit=1)
    await start(client, "limited-one")
    refused = await codebuild(client, "StartBuild", {"projectName": "limited-one"})
    assert refused.json()["__type"] == "AccountLimitExceededException"
    assert "project" in refused.json()["message"]


async def test_a_build_is_retried_as_a_new_one(
    client: Aws, builds_on: None, recorder: Recorder
) -> None:
    await project(client, "retry-one")
    original = await start(client, "retry-one")
    retried = await codebuild(client, "RetryBuild", {"id": original["id"], "idempotencyToken": "r"})
    assert retried.status_code == 200
    assert retried.json()["build"]["id"] != original["id"]
    assert retried.json()["build"]["buildNumber"] == 2
    same = await codebuild(client, "RetryBuild", {"id": original["id"], "idempotencyToken": "r"})
    assert same.json()["build"]["id"] == retried.json()["build"]["id"]
    missing = await codebuild(client, "RetryBuild", {"id": "retry-one:nothing"})
    assert missing.json()["__type"] == "ResourceNotFoundException"


async def test_builds_are_read_in_a_batch(client: Aws, builds_on: None, recorder: Recorder) -> None:
    await project(client, "read-one")
    built = await start(client, "read-one")
    response = await codebuild(client, "BatchGetBuilds", {"ids": [built["id"], "read-one:gone"]})
    assert response.status_code == 200
    assert [b["id"] for b in response.json()["builds"]] == [built["id"]]
    assert response.json()["buildsNotFound"] == ["read-one:gone"]
    for bad in ([], list(range(101))):
        refused = await codebuild(client, "BatchGetBuilds", {"ids": bad})
        assert refused.json()["__type"] == "InvalidInputException"


async def test_builds_are_listed_newest_first_in_pages(
    cloud: FastAPI, client: Aws, builds_on: None, recorder: Recorder
) -> None:
    await project(client, "many-one")
    ids = []
    for _ in range(101):
        built = await start(client, "many-one")
        await set_status(cloud, built["id"], "SUCCEEDED")
        ids.append(built["id"])
    first = await codebuild(client, "ListBuilds", {})
    assert first.json()["ids"][0] == ids[-1]
    assert len(first.json()["ids"]) == 100
    token = first.json()["nextToken"]
    second = await codebuild(client, "ListBuilds", {"nextToken": token})
    assert second.json()["ids"] == [ids[0]]
    ascending = await codebuild(client, "ListBuilds", {"sortOrder": "ASCENDING"})
    assert ascending.json()["ids"][0] == ids[0]
    per_project = await codebuild(client, "ListBuildsForProject", {"projectName": "many-one"})
    assert len(per_project.json()["ids"]) == 100
    nothing = await codebuild(client, "ListBuildsForProject", {"projectName": "none"})
    assert nothing.json()["__type"] == "ResourceNotFoundException"


async def test_a_running_build_is_asked_to_stop(
    cloud: FastAPI, client: Aws, builds_on: None, recorder: Recorder
) -> None:
    await project(client, "stop-one")
    built = await start(client, "stop-one")
    stopped = await codebuild(client, "StopBuild", {"id": built["id"]})
    assert stopped.status_code == 200
    assert stopped.json()["build"]["buildStatus"] == "IN_PROGRESS"
    async with cloud.state.sessions.begin() as session:
        row = await session.scalar(select(CloudBuild).where(CloudBuild.build_id == built["id"]))
        assert row is not None
        assert row.stop_requested is True
    unknown = await codebuild(client, "StopBuild", {"id": "stop-one:nothing"})
    assert unknown.json()["__type"] == "ResourceNotFoundException"


async def test_a_finished_build_is_not_asked_to_stop(
    cloud: FastAPI, client: Aws, builds_on: None, recorder: Recorder
) -> None:
    await project(client, "done-one")
    built = await start(client, "done-one")
    await set_status(cloud, built["id"], "SUCCEEDED")
    response = await codebuild(client, "StopBuild", {"id": built["id"]})
    assert response.json()["build"]["buildStatus"] == "SUCCEEDED"
    async with cloud.state.sessions.begin() as session:
        row = await session.scalar(select(CloudBuild).where(CloudBuild.build_id == built["id"]))
        assert row is not None
        assert row.stop_requested is False


async def test_finished_builds_are_deleted_and_running_ones_are_kept(
    cloud: FastAPI, client: Aws, builds_on: None, recorder: Recorder
) -> None:
    await project(client, "delete-one")
    done = await start(client, "delete-one")
    running = await start(client, "delete-one")
    await set_status(cloud, done["id"], "SUCCEEDED")
    response = await codebuild(
        client,
        "BatchDeleteBuilds",
        {"ids": [done["id"], running["id"], "delete-one:gone"]},
    )
    assert response.json()["buildsDeleted"] == [done["id"]]
    refused = {item["id"]: item["statusCode"] for item in response.json()["buildsNotDeleted"]}
    assert refused == {
        running["id"]: "BUILD_IN_PROGRESS",
        "delete-one:gone": "BUILD_NOT_FOUND",
    }
    bad = await codebuild(client, "BatchDeleteBuilds", {"ids": []})
    assert bad.json()["__type"] == "InvalidInputException"
