"""CodeBuild's project calls over HTTP: create, read, change, list and delete, with the settings a
project may take on this machine and the refusals of the rest. The key may use every project name,
so it is made with `function_prefix` set to "".
"""

import json
from collections.abc import AsyncIterator, Iterator
from copy import deepcopy
from typing import Any

import pytest
from fastapi import FastAPI

from app.cloud.auth import add_key
from app.cloud.compute.amazon_functions_common import use_settings
from app.cloud.compute.settings_compute import ComputeSettings

from .conftest import SECRET, Aws

TARGET = "application/x-amz-json-1.1"
SPEC = json.dumps({"version": "0.2", "phases": {"build": {"commands": ["echo hi"]}}})
BASE: dict[str, Any] = {
    "source": {"type": "NO_SOURCE", "buildspec": SPEC},
    "artifacts": {"type": "NO_ARTIFACTS"},
    "environment": {
        "type": "LINUX_CONTAINER",
        "image": "alpine:3.20",
        "computeType": "BUILD_GENERAL1_SMALL",
    },
    "serviceRole": "arn:aws:iam::000000000000:role/build",
}


@pytest.fixture
def builds_on() -> Iterator[None]:
    use_settings(ComputeSettings.model_validate({"builds_enabled": True}))
    yield None
    use_settings(None)


@pytest.fixture
async def client(aws: Aws, cloud: FastAPI) -> AsyncIterator[Aws]:
    async with cloud.state.sessions.begin() as session:
        await add_key(session, SECRET, None, None, "proj-key", "proj-secret", function_prefix="")
    yield Aws(aws.http, "proj-key", "proj-secret")


async def codebuild(client: Aws, operation: str, body: dict[str, Any]) -> Any:
    headers = {"content-type": TARGET, "x-amz-target": f"CodeBuild_20161006.{operation}"}
    return await client.send("POST", "/", json.dumps(body).encode(), headers, "codebuild")


def new(name: str, **changes: Any) -> dict[str, Any]:
    """A project body for `name`, with the given parts replaced."""
    body = deepcopy(BASE) | {"name": name}
    body.update(changes)
    return body


async def create(client: Aws, name: str, **changes: Any) -> Any:
    return await codebuild(client, "CreateProject", new(name, **changes))


async def test_a_project_is_made_read_changed_and_deleted(client: Aws, builds_on: None) -> None:
    made = await create(
        client,
        "proj-one",
        description="the first",
        timeoutInMinutes=30,
        concurrentBuildLimit=1,
        tags=[{"key": "team", "value": "ops"}],
        environment={
            "type": "LINUX_CONTAINER",
            "image": "alpine:3.20",
            "computeType": "BUILD_GENERAL1_MEDIUM",
            "environmentVariables": [{"name": "MODE", "value": "fast"}],
        },
    )
    assert made.status_code == 200, made.text
    project = made.json()["project"]
    assert project["name"] == "proj-one"
    assert project["description"] == "the first"
    assert project["timeoutInMinutes"] == 30
    assert project["concurrentBuildLimit"] == 1
    assert project["environment"]["computeType"] == "BUILD_GENERAL1_MEDIUM"
    assert project["environment"]["environmentVariables"] == [
        {"name": "MODE", "value": "fast", "type": "PLAINTEXT"}
    ]
    assert project["tags"] == [{"key": "team", "value": "ops"}]
    assert project["logsConfig"]["cloudWatchLogs"]["status"] == "DISABLED"

    changed = await codebuild(
        client,
        "UpdateProject",
        {"name": "proj-one", "description": "changed", "timeoutInMinutes": 10, "tags": []},
    )
    assert changed.status_code == 200
    assert changed.json()["project"]["description"] == "changed"
    assert changed.json()["project"]["timeoutInMinutes"] == 10
    assert changed.json()["project"]["tags"] == []
    assert changed.json()["project"]["environment"]["computeType"] == "BUILD_GENERAL1_MEDIUM"

    deleted = await codebuild(client, "DeleteProject", {"name": "proj-one"})
    assert deleted.status_code == 200
    gone = await codebuild(client, "BatchGetProjects", {"names": ["proj-one"]})
    assert gone.json()["projectsNotFound"] == ["proj-one"]


async def test_a_project_can_replace_its_source_and_environment(
    client: Aws, builds_on: None
) -> None:
    await create(client, "swap-one")
    other = json.dumps({"version": "0.2", "phases": {"build": {"commands": ["echo two"]}}})
    changed = await codebuild(
        client,
        "UpdateProject",
        {
            "name": "swap-one",
            "source": {"type": "NO_SOURCE", "buildspec": other},
            "environment": {
                "type": "LINUX_CONTAINER",
                "image": "alpine:3.21",
                "computeType": "BUILD_GENERAL1_LARGE",
            },
        },
    )
    assert changed.status_code == 200
    assert changed.json()["project"]["source"]["buildspec"] == other
    assert changed.json()["project"]["environment"]["image"] == "alpine:3.21"


@pytest.mark.parametrize(
    "changes",
    [
        {"name": "x"},
        {"name": "-bad-name"},
        {"name": "has space"},
        {"name": 7},
        {"source": "not-an-object"},
        {"source": {"type": "GITHUB", "location": "https://example.invalid/r.git"}},
        {"source": {"type": "NO_SOURCE", "buildspec": SPEC, "location": "x"}},
        {"source": {"type": "NO_SOURCE", "buildspec": 7}},
        {"source": {"type": "NO_SOURCE", "buildspec": "version: 0.2\nphases: {}\n"}},
        {"artifacts": {"type": "S3"}},
        {"environment": "linux"},
        {
            "environment": {
                "type": "WINDOWS_CONTAINER",
                "image": "x",
                "computeType": "BUILD_GENERAL1_SMALL",
            }
        },
        {
            "environment": {
                "type": "LINUX_CONTAINER",
                "image": "alpine",
                "computeType": "BUILD_GENERAL1_SMALL",
                "privilegedMode": True,
            }
        },
        {
            "environment": {
                "type": "LINUX_CONTAINER",
                "image": "bad image!",
                "computeType": "BUILD_GENERAL1_SMALL",
            }
        },
        {
            "environment": {
                "type": "LINUX_CONTAINER",
                "image": "alpine",
                "computeType": "BUILD_GENERAL2_2XLARGE",
            }
        },
        {
            "environment": {
                "type": "LINUX_CONTAINER",
                "image": "alpine",
                "computeType": "BUILD_GENERAL1_SMALL",
                "environmentVariables": [{"name": "A", "value": "1", "type": "PARAMETER_STORE"}],
            }
        },
        {
            "environment": {
                "type": "LINUX_CONTAINER",
                "image": "alpine",
                "computeType": "BUILD_GENERAL1_SMALL",
                "environmentVariables": [{"name": "", "value": "1"}],
            }
        },
        {
            "environment": {
                "type": "LINUX_CONTAINER",
                "image": "alpine",
                "computeType": "BUILD_GENERAL1_SMALL",
                "environmentVariables": [{"name": f"V{i}", "value": "1"} for i in range(65)],
            }
        },
        {"timeoutInMinutes": 4},
        {"timeoutInMinutes": True},
        {"concurrentBuildLimit": 0},
        {"concurrentBuildLimit": 50},
        {"description": "x" * 256},
        {"cache": {"type": "S3"}},
        {"logsConfig": {"cloudWatchLogs": {"status": "ENABLED"}}},
        {"vpcConfig": {"vpcId": "vpc-1"}},
        {"serviceRole": 7},
    ],
)
async def test_a_project_setting_the_machine_does_not_take_is_refused(
    client: Aws, builds_on: None, changes: dict[str, Any]
) -> None:
    body = deepcopy(BASE) | {"name": "refuse-one"} | changes
    response = await codebuild(client, "CreateProject", body)
    assert response.status_code == 400, changes


@pytest.mark.parametrize("missing", ["source", "artifacts", "environment", "serviceRole"])
async def test_a_project_needs_its_main_parts(client: Aws, builds_on: None, missing: str) -> None:
    body = new("needs-one")
    del body[missing]
    response = await codebuild(client, "CreateProject", body)
    assert response.status_code == 400


async def test_a_project_name_is_made_once_and_kept_to_the_key_and_the_limit(
    cloud: FastAPI, aws: Aws, client: Aws, builds_on: None
) -> None:
    assert (await create(client, "once-one")).status_code == 200
    again = await create(client, "once-one")
    assert again.json()["__type"] == "ResourceAlreadyExistsException"

    async with cloud.state.sessions.begin() as session:
        await add_key(
            session, SECRET, None, None, "app-proj", "app-proj-secret", function_prefix="app-"
        )
    limited = Aws(aws.http, "app-proj", "app-proj-secret")
    denied = await create(limited, "other-one")
    assert denied.json()["__type"] == "AccessDeniedException"

    use_settings(ComputeSettings.model_validate({"builds_enabled": True, "builds_max_projects": 1}))
    try:
        full = await create(client, "second-one")
    finally:
        use_settings(ComputeSettings.model_validate({"builds_enabled": True}))
    assert full.json()["__type"] == "AccountLimitExceededException"


async def test_projects_are_read_in_a_batch_with_their_missing_names(
    client: Aws, builds_on: None
) -> None:
    await create(client, "batch-one")
    response = await codebuild(client, "BatchGetProjects", {"names": ["batch-one", "batch-two"]})
    assert [p["name"] for p in response.json()["projects"]] == ["batch-one"]
    assert response.json()["projectsNotFound"] == ["batch-two"]
    for bad in ([], list(range(101))):
        refused = await codebuild(client, "BatchGetProjects", {"names": bad})
        assert refused.json()["__type"] == "InvalidInputException"


async def test_a_key_sees_only_the_projects_of_its_prefix(
    cloud: FastAPI, aws: Aws, client: Aws, builds_on: None
) -> None:
    await create(client, "app-visible")
    await create(client, "hidden-one")
    async with cloud.state.sessions.begin() as session:
        await add_key(
            session, SECRET, None, None, "app-list", "app-list-secret", function_prefix="app-"
        )
    limited = Aws(aws.http, "app-list", "app-list-secret")
    listed = await codebuild(limited, "ListProjects", {})
    assert listed.json()["projects"] == ["app-visible"]
    batch = await codebuild(limited, "BatchGetProjects", {"names": ["hidden-one"]})
    assert batch.json()["projectsNotFound"] == ["hidden-one"]


async def test_projects_are_listed_in_pages_and_in_reverse(client: Aws, builds_on: None) -> None:
    for name in ("list-a", "list-b", "list-c"):
        await create(client, name)
    everything = await codebuild(client, "ListProjects", {})
    assert everything.json()["projects"] == ["list-a", "list-b", "list-c"]
    descending = await codebuild(client, "ListProjects", {"sortOrder": "DESCENDING"})
    assert descending.json()["projects"] == ["list-c", "list-b", "list-a"]

    pages = await codebuild(client, "ListProjects", {"nextToken": "list-a"})
    assert pages.json()["projects"] == ["list-b", "list-c"]
    unknown = await codebuild(client, "ListProjects", {"nextToken": "no-such"})
    assert unknown.json()["projects"] == []


async def test_a_project_the_key_may_not_use_is_not_deleted(
    cloud: FastAPI, aws: Aws, client: Aws, builds_on: None
) -> None:
    await create(client, "keep-me")
    async with cloud.state.sessions.begin() as session:
        await add_key(
            session, SECRET, None, None, "app-del", "app-del-secret", function_prefix="app-"
        )
    limited = Aws(aws.http, "app-del", "app-del-secret")
    refused = await codebuild(limited, "DeleteProject", {"name": "keep-me"})
    assert refused.json()["__type"] == "AccessDeniedException"
    still = await codebuild(client, "BatchGetProjects", {"names": ["keep-me"]})
    assert [p["name"] for p in still.json()["projects"]] == ["keep-me"]
    absent = await codebuild(client, "DeleteProject", {"name": "never-made"})
    assert absent.status_code == 200


async def test_an_update_of_a_missing_project_is_refused(client: Aws, builds_on: None) -> None:
    response = await codebuild(client, "UpdateProject", {"name": "never-made"})
    assert response.json()["__type"] == "ResourceNotFoundException"


async def test_logs_that_are_off_are_accepted_and_the_others_refused(
    client: Aws, builds_on: None
) -> None:
    off = await create(
        client, "logs-off", logsConfig={"s3Logs": "x", "cloudWatchLogs": {"status": "DISABLED"}}
    )
    assert off.status_code == 200
    on = await create(client, "logs-on", logsConfig={"s3Logs": {"status": "ENABLED"}})
    assert on.status_code == 400


async def test_a_project_list_goes_on_past_a_hundred(client: Aws, builds_on: None) -> None:
    use_settings(
        ComputeSettings.model_validate({"builds_enabled": True, "builds_max_projects": 1000})
    )
    try:
        for index in range(101):
            assert (await create(client, f"many-{index:03d}")).status_code == 200
    finally:
        use_settings(ComputeSettings.model_validate({"builds_enabled": True}))
    first = await codebuild(client, "ListProjects", {})
    assert len(first.json()["projects"]) == 100
    second = await codebuild(client, "ListProjects", {"nextToken": first.json()["nextToken"]})
    assert second.json()["projects"] == ["many-100"]
