"""CodeBuild over the cloud server: the switch, the refusals, and the project calls kept in the
database.

A build itself needs the container service, so a start is checked here only as far as its refusal
goes.
"""

import json
from collections.abc import Iterator
from typing import Any

import pytest
from fastapi import FastAPI

from app.cloud.auth import add_key
from app.cloud.compute.amazon_functions_common import use_settings
from app.cloud.compute.amazon_functions_execute import set_executor
from app.cloud.compute.settings_compute import ComputeSettings

from .conftest import SECRET, Aws

TARGET = "application/x-amz-json-1.1"
BUILD_SPEC = json.dumps({"version": "0.2", "phases": {"build": {"commands": ["echo hello"]}}})


@pytest.fixture
def builds_on() -> Iterator[None]:
    use_settings(ComputeSettings.model_validate({"builds_enabled": True}))
    yield None
    use_settings(None)


@pytest.fixture
async def build_client(aws: Aws, cloud: FastAPI) -> Aws:
    async with cloud.state.sessions.begin() as session:
        await add_key(session, SECRET, None, None, "cb-key", "cb-secret", function_prefix="")
    return Aws(aws.http, "cb-key", "cb-secret")


async def codebuild(client: Aws, operation: str, body: dict[str, Any]) -> Any:
    headers = {"content-type": TARGET, "x-amz-target": f"CodeBuild_20161006.{operation}"}
    return await client.send("POST", "/", json.dumps(body).encode(), headers, "codebuild")


def project_body(name: str) -> dict[str, Any]:
    return {
        "name": name,
        "source": {"type": "NO_SOURCE", "buildspec": BUILD_SPEC},
        "artifacts": {"type": "NO_ARTIFACTS"},
        "environment": {
            "type": "LINUX_CONTAINER",
            "image": "alpine:3.20",
            "computeType": "BUILD_GENERAL1_SMALL",
        },
        "serviceRole": "arn:aws:iam::000000000000:role/build",
    }


async def test_builds_are_off_until_the_switch_is_on(build_client: Aws) -> None:
    use_settings(ComputeSettings.model_validate({}))
    try:
        response = await codebuild(build_client, "ListProjects", {})
    finally:
        use_settings(None)
    assert response.status_code == 400
    assert response.headers["x-amzn-errortype"] == "InvalidInputException"
    assert "BUILDS_ENABLED" in response.json()["message"]


async def test_a_refused_operation_gives_its_reason(build_client: Aws, builds_on: None) -> None:
    response = await codebuild(build_client, "CreateWebhook", {})
    assert response.status_code == 400
    assert "Webhooks are not served" in response.json()["message"]


async def test_an_unknown_operation_is_named_as_such(build_client: Aws, builds_on: None) -> None:
    response = await codebuild(build_client, "NoSuchThing", {})
    assert response.headers["x-amzn-errortype"] == "UnknownOperationException"


async def test_a_project_is_created_read_listed_and_deleted(
    build_client: Aws, builds_on: None
) -> None:
    made = await codebuild(build_client, "CreateProject", project_body("site-build"))
    assert made.status_code == 200
    assert made.json()["project"]["name"] == "site-build"
    assert made.json()["project"]["environment"]["computeType"] == "BUILD_GENERAL1_SMALL"

    found = await codebuild(build_client, "BatchGetProjects", {"names": ["site-build", "missing"]})
    assert [p["name"] for p in found.json()["projects"]] == ["site-build"]
    assert found.json()["projectsNotFound"] == ["missing"]

    listed = await codebuild(build_client, "ListProjects", {})
    assert listed.json()["projects"] == ["site-build"]

    gone = await codebuild(build_client, "DeleteProject", {"name": "site-build"})
    assert gone.status_code == 200
    again = await codebuild(build_client, "ListProjects", {})
    assert again.json()["projects"] == []


async def test_a_build_with_no_runner_is_refused_before_it_is_kept(
    build_client: Aws, builds_on: None
) -> None:
    set_executor(None)
    await codebuild(build_client, "CreateProject", project_body("run-me"))
    started = await codebuild(build_client, "StartBuild", {"projectName": "run-me"})
    assert started.status_code == 400
    assert "container service" in started.json()["message"]
    listed = await codebuild(build_client, "ListBuilds", {})
    assert listed.json()["ids"] == []


async def test_a_yaml_buildspec_is_refused(build_client: Aws, builds_on: None) -> None:
    body = project_body("yaml-one")
    body["source"]["buildspec"] = "version: 0.2\nphases: {}\n"
    response = await codebuild(build_client, "CreateProject", body)
    assert response.status_code == 400
    assert "YAML is not read here" in response.json()["message"]


async def test_a_build_call_whose_body_is_not_an_object_is_refused(
    build_client: Aws, builds_on: None
) -> None:
    headers = {"content-type": TARGET, "x-amz-target": "CodeBuild_20161006.ListBuilds"}
    response = await build_client.send("POST", "/", b"[1]", headers, "codebuild")
    assert response.status_code == 400
    assert response.json()["__type"] == "InvalidInputException"
