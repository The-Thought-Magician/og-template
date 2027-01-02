"""Azure Pipelines through the server's door: the switches that turn builds off, the Basic sign-in
and its refusals, the locations, the definitions, the builds with their logs and timeline, and the
paths this machine does not serve. No runner is set, so a queue call is refused; the build rows of
the build tests are made in the database. No container starts."""

import base64
import json
from collections.abc import Iterator
from datetime import UTC, datetime
from typing import Any, cast

import httpx
import pytest
from fastapi import FastAPI
from pydantic import SecretStr
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.cloud.call import Call, Refused, Request
from app.cloud.compute import azure_pipelines as ap
from app.cloud.compute import azure_pipelines_locations as locations
from app.cloud.compute import azure_pipelines_run as run_mod
from app.cloud.compute.tables_azure_pipelines import (
    AzurePipelineBuild,
    AzurePipelineDefinition,
    AzurePipelineLog,
)
from app.cloud.containers.client import OFF as CONTAINERS_OFF
from app.cloud.keys import make_azure
from app.config import Settings
from tests.cloud.network_azure_support import http  # noqa: F401 (the fixture is used by name)

ORG = "org1"
PROJECT = "proj1"
BASE = f"/{ORG}/{PROJECT}/_apis/build"
DEFS = f"{BASE}/definitions"
BUILDS = f"{BASE}/builds"
VERSION = {"api-version": "7.1"}
AZURE_REFUSAL = "UnauthorizedRequestException"


def _definition(name: str) -> dict[str, Any]:
    step = {
        "task": {"id": "6c731c3c-3c68-459a-a5c9-bde6e6595b5b", "versionSpec": "3.*"},
        "displayName": "Say",
        "inputs": {"script": "echo hi"},
    }
    return {
        "name": name,
        "process": {
            "type": 1,
            "phases": [{"name": "Agent job", "target": {"type": 1}, "steps": [step]}],
        },
    }


def basic(user: str, password: str) -> dict[str, str]:
    token = base64.b64encode(f"{user}:{password}".encode()).decode()
    return {"authorization": f"Basic {token}"}


def refusal(response: httpx.Response) -> tuple[int, str, str]:
    body = response.json()
    return response.status_code, body["typeKey"], body["message"]


async def send(
    http: httpx.AsyncClient,
    method: str,
    path: str,
    headers: dict[str, str],
    body: Any = None,
    raw: bytes | None = None,
    query: dict[str, str] | None = None,
) -> httpx.Response:
    content = raw if raw is not None else (None if body is None else json.dumps(body).encode())
    return await http.request(
        method, path, params=VERSION | (query or {}), headers=headers, content=content
    )


@pytest.fixture
def switches(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """Builds on: the Azure Pipelines switch and the container switch, in the environment. No
    runner is set, so a build can be queued only by a runner the server starts."""
    monkeypatch.setenv("AZURE_PIPELINES_ENABLED", "true")
    monkeypatch.setenv("CLOUD_RUN_CONTAINERS", "true")
    run_mod.use_runner(None)
    yield
    run_mod.use_runner(None)


@pytest.fixture
async def owner(cloud: FastAPI, cloud_settings: Settings) -> dict[str, str]:
    """An Azure key that may use every definition of every project."""
    async with cloud.state.sessions.begin() as session:
        text = await make_azure(session, cloud_settings, None, functions="")
    return dict(line.split("=", 1) for line in text.splitlines())


@pytest.fixture
def owner_headers(owner: dict[str, str]) -> dict[str, str]:
    return basic(owner["AZURE_CLIENT_ID"], owner["AZURE_CLIENT_SECRET"])


async def make_build(cloud: FastAPI, lines: str | None = None) -> tuple[int, int]:
    """A definition and one build of it, with a log when `lines` is given. Returns both IDs."""
    async with cloud.state.sessions.begin() as session:
        definition = AzurePipelineDefinition(
            organization=ORG, project=PROJECT, name="nightly", body=_definition("nightly")
        )
        session.add(definition)
        await session.flush()
        build = AzurePipelineBuild(
            organization=ORG,
            project=PROJECT,
            definition_id=definition.id,
            number="1",
            status="notStarted",
            body={"process": {"phases": []}},
        )
        session.add(build)
        await session.flush()
        if lines is not None:
            session.add(
                AzurePipelineLog(
                    build_id=build.id, log_id=1, content=lines, line_count=len(lines.splitlines())
                )
            )
            await session.flush()
        return definition.id, build.id


async def build_row(cloud: FastAPI, build_id: int) -> AzurePipelineBuild:
    async with cloud.state.sessions.begin() as session:
        row = await session.get(AzurePipelineBuild, build_id)
        assert row is not None
        session.expunge(row)
        return row


async def test_builds_are_off_until_the_pipelines_switch_is_on(
    http: httpx.AsyncClient, monkeypatch: pytest.MonkeyPatch, owner_headers: dict[str, str]
) -> None:
    """With the pipelines switch off, the call is refused with its sentence before any key is read;
    with the container switch off too, the container sentence is given instead."""
    monkeypatch.setenv("AZURE_PIPELINES_ENABLED", "false")
    monkeypatch.setenv("CLOUD_RUN_CONTAINERS", "true")
    off = await send(http, "GET", BASE, {})
    assert refusal(off) == (400, "NotSupportedException", ap.OFF)
    monkeypatch.setenv("AZURE_PIPELINES_ENABLED", "true")
    monkeypatch.setenv("CLOUD_RUN_CONTAINERS", "false")
    no_containers = await send(http, "GET", DEFS, owner_headers)
    assert refusal(no_containers) == (400, "NotSupportedException", CONTAINERS_OFF)


@pytest.mark.parametrize("method", ["GET", "OPTIONS"])
async def test_the_locations_answer_to_a_get_or_options_with_a_sign_in(
    http: httpx.AsyncClient, switches: None, owner_headers: dict[str, str], method: str
) -> None:
    """The Azure DevOps client sends OPTIONS first, to find the addresses of the other calls."""
    response = await send(http, method, f"/{ORG}/_apis", owner_headers)
    assert response.status_code == 200
    assert response.json() == locations.options_body()


async def test_a_locations_call_with_another_method_is_not_served(
    http: httpx.AsyncClient, switches: None, owner_headers: dict[str, str]
) -> None:
    response = await send(http, "POST", f"/{ORG}/_apis", owner_headers, body={})
    assert refusal(response) == (400, "NotSupportedException", ap.NOT_SERVED)


@pytest.mark.parametrize(
    "headers",
    [{}, {"authorization": "Bearer some-token"}, {"authorization": "Basic !!not-base64"}],
)
async def test_a_call_without_a_basic_sign_in_is_unauthorized_with_a_challenge(
    http: httpx.AsyncClient, switches: None, headers: dict[str, str]
) -> None:
    response = await send(http, "GET", DEFS, headers)
    assert refusal(response) == (401, AZURE_REFUSAL, ap.SIGN_IN)
    assert response.headers["www-authenticate"] == 'Basic realm="Azure DevOps"'


async def test_a_sign_in_must_name_a_key_this_server_knows(
    http: httpx.AsyncClient, switches: None
) -> None:
    response = await send(http, "GET", DEFS, basic("no-such-key", "secret"))
    assert refusal(response) == (
        401,
        AZURE_REFUSAL,
        "The key is not known or is not an Azure key.",
    )


async def test_a_sign_in_with_the_wrong_secret_is_refused(
    http: httpx.AsyncClient, switches: None, owner: dict[str, str]
) -> None:
    response = await send(http, "GET", DEFS, basic(owner["AZURE_CLIENT_ID"], "not-the-secret"))
    assert refusal(response) == (401, AZURE_REFUSAL, "The key's secret is not right.")


async def test_a_key_made_under_another_cloud_secret_cannot_sign_in(
    cloud: FastAPI, http: httpx.AsyncClient, switches: None, cloud_settings: Settings
) -> None:
    other = cloud_settings.model_copy(update={"cloud_secret": SecretStr("another-secret")})
    async with cloud.state.sessions.begin() as session:
        text = await make_azure(session, other, None, functions="")
    creds = dict(line.split("=", 1) for line in text.splitlines())
    response = await send(
        http, "GET", DEFS, basic(creds["AZURE_CLIENT_ID"], creds["AZURE_CLIENT_SECRET"])
    )
    assert refusal(response) == (
        401,
        AZURE_REFUSAL,
        "This key was made with another CLOUD_SECRET.",
    )


async def test_a_definition_is_created_read_listed_changed_and_deleted_through_the_door(
    http: httpx.AsyncClient, switches: None, owner_headers: dict[str, str]
) -> None:
    created = await send(http, "POST", DEFS, owner_headers, body=_definition("alpha"))
    assert created.status_code == 200
    definition_id = created.json()["id"]
    assert created.json()["name"] == "alpha" and created.json()["revision"] == 1

    got = await send(http, "GET", f"{DEFS}/{definition_id}", owner_headers)
    assert got.json()["name"] == "alpha"
    listed = await send(http, "GET", DEFS, owner_headers)
    assert listed.json()["count"] == 1
    assert listed.json()["value"][0]["id"] == definition_id

    changed = await send(http, "PUT", f"{DEFS}/{definition_id}", owner_headers, _definition("beta"))
    assert changed.json()["name"] == "beta" and changed.json()["revision"] == 2

    deleted = await send(http, "DELETE", f"{DEFS}/{definition_id}", owner_headers)
    assert deleted.status_code == 204
    gone = await send(http, "GET", f"{DEFS}/{definition_id}", owner_headers)
    assert refusal(gone) == (404, "NotFoundException", "The definition was not found.")


async def test_a_definition_path_with_a_bad_id_or_an_unserved_method_is_refused(
    http: httpx.AsyncClient, switches: None, owner_headers: dict[str, str]
) -> None:
    bad_id = await send(http, "GET", f"{DEFS}/abc", owner_headers)
    assert refusal(bad_id) == (400, "ValidationException", "The definition is a whole number.")
    patched = await send(http, "PATCH", f"{DEFS}/1", owner_headers, body={})
    assert refusal(patched) == (400, "NotSupportedException", ap.NOT_SERVED)
    put_list = await send(http, "PUT", DEFS, owner_headers, body={})
    assert refusal(put_list) == (400, "NotSupportedException", ap.NOT_SERVED)


async def test_a_queue_call_is_refused_when_no_runner_is_set_and_keeps_no_build(
    cloud: FastAPI, http: httpx.AsyncClient, switches: None, owner_headers: dict[str, str]
) -> None:
    created = await send(http, "POST", DEFS, owner_headers, body=_definition("queued"))
    queue = {"definition": {"id": created.json()["id"]}}
    response = await send(http, "POST", BUILDS, owner_headers, body=queue)
    assert refusal(response) == (400, "FAILED_PRECONDITION", run_mod.OFF)
    listed = await send(http, "GET", BUILDS, owner_headers)
    assert listed.json()["count"] == 0
    assert (await build_row_count(cloud)) == 0


async def build_row_count(cloud: FastAPI) -> int:
    async with cloud.state.sessions.begin() as session:
        return len((await session.scalars(select(AzurePipelineBuild))).all())


async def test_a_queue_body_that_is_not_json_or_not_an_object_is_refused(
    http: httpx.AsyncClient, switches: None, owner_headers: dict[str, str]
) -> None:
    not_json = await send(http, "POST", BUILDS, owner_headers, raw=b"{not json")
    assert refusal(not_json) == (400, "ValidationException", ap.UNKNOWN_BODY)
    no_body = await send(http, "POST", BUILDS, owner_headers)
    assert refusal(no_body) == (400, "ValidationException", "The build is a JSON object.")


async def test_a_build_is_read_logged_timelined_cancelled_and_deleted_through_the_door(
    cloud: FastAPI, http: httpx.AsyncClient, switches: None, owner_headers: dict[str, str]
) -> None:
    definition_id, build_id = await make_build(cloud, lines="line one\nline two")
    path = f"{BUILDS}/{build_id}"

    got = await send(http, "GET", path, owner_headers)
    assert got.json()["id"] == build_id and got.json()["definition"]["id"] == definition_id
    listed = await send(http, "GET", BUILDS, owner_headers)
    assert listed.json()["count"] == 1

    cancelled = await send(http, "PATCH", path, owner_headers, body={"status": "cancelling"})
    assert cancelled.json()["status"] == "cancelling"
    assert (await build_row(cloud, build_id)).cancel_requested is True
    finished = await send(http, "PATCH", path, owner_headers, body={"status": "succeeded"})
    assert refusal(finished) == (
        400,
        "NotSupportedException",
        "A build can only be cancelled: its status is set by the machine.",
    )
    running = await send(http, "DELETE", path, owner_headers)
    assert running.status_code == 400 and running.json()["message"].startswith("A build that")

    logs = await send(http, "GET", f"{path}/logs", owner_headers)
    assert logs.json()["count"] == 1
    text = await send(http, "GET", f"{path}/logs/1", owner_headers, query={"startLine": "2"})
    assert text.headers["content-type"].startswith("text/plain")
    assert text.text == "line two\n"
    missing_log = await send(http, "GET", f"{path}/logs/9", owner_headers)
    assert refusal(missing_log) == (404, "NotFoundException", "The log was not found.")
    bad_log = await send(http, "GET", f"{path}/logs/x", owner_headers)
    assert refusal(bad_log) == (400, "ValidationException", "The log is a whole number.")

    timeline = await send(http, "GET", f"{path}/timeline", owner_headers)
    assert timeline.status_code == 200
    named = await send(http, "GET", f"{path}/timeline/timeline-{build_id}", owner_headers)
    assert named.status_code == 200
    other = await send(http, "GET", f"{path}/timeline/other", owner_headers)
    assert refusal(other) == (404, "NotFoundException", "The timeline was not found.")

    async with cloud.state.sessions.begin() as session:
        row = await session.get(AzurePipelineBuild, build_id)
        assert row is not None
        row.status = "completed"
    removed = await send(http, "DELETE", path, owner_headers)
    assert removed.status_code == 204
    gone = await send(http, "GET", path, owner_headers)
    assert refusal(gone) == (404, "NotFoundException", "The build was not found.")


async def test_a_build_path_this_machine_does_not_serve_is_refused(
    http: httpx.AsyncClient, switches: None, owner_headers: dict[str, str]
) -> None:
    unserved = [
        ("GET", BASE),
        ("GET", f"{BASE}/other"),
        ("GET", f"{BUILDS}/1/logs/1/extra"),
        ("GET", f"{BUILDS}/1/timeline/x/y"),
        ("POST", f"{BUILDS}/1/timeline"),
        ("PUT", BUILDS),
        ("POST", f"{BUILDS}/1"),
        ("GET", f"{DEFS}/1/extra"),
    ]
    for method, path in unserved:
        response = await send(http, method, path, owner_headers, body={})
        assert refusal(response) == (400, "NotSupportedException", ap.NOT_SERVED), path
    bad_build = await send(http, "GET", f"{BUILDS}/x", owner_headers)
    assert refusal(bad_build) == (400, "ValidationException", "The build is a whole number.")


async def test_a_path_that_is_not_azures_is_refused_by_the_answer_itself(
    cloud_settings: Settings, switches: None
) -> None:
    """Serving first checks the path, so this is the answer's own refusal for a path it does not
    claim: it says the path was not found and reads nothing else."""
    request = Request(
        method="GET",
        raw_path="/not-azure/x",
        query="",
        headers={},
        body=b"",
        request_id="r1",
    )
    call = Call(
        request=request,
        session=cast(AsyncSession, None),
        settings=cloud_settings,
        now=datetime(2027, 1, 1, tzinfo=UTC),
    )
    with pytest.raises(Refused) as error:
        await ap.answer(call)
    assert (error.value.status, error.value.code) == (404, "NotFoundException")
    assert error.value.message == "The path was not found."


async def test_the_options_list_has_the_location_service_the_client_looks_for(
    http: httpx.AsyncClient, switches: None, owner_headers: dict[str, str]
) -> None:
    """The client finds the location service in this list; if it is not there, it asks the
    deployment address, which this server does not answer."""
    response = await send(http, "GET", f"/{ORG}/_apis", owner_headers)
    ids = [entry["id"] for entry in response.json()["value"]]
    assert "e81700f7-3be2-46de-8624-2eb35882fcaa" in ids


async def test_the_resource_areas_are_an_empty_collection_on_this_server(
    http: httpx.AsyncClient, switches: None, owner_headers: dict[str, str]
) -> None:
    """An empty list of areas means each client uses this server's own address."""
    response = await send(http, "GET", f"/{ORG}/_apis/resourceAreas", owner_headers)
    assert response.status_code == 200
    assert response.json() == {"count": 0, "value": []}


async def test_resource_areas_with_another_method_are_not_served(
    http: httpx.AsyncClient, switches: None, owner_headers: dict[str, str]
) -> None:
    response = await send(http, "POST", f"/{ORG}/_apis/resourceAreas", owner_headers, body={})
    assert refusal(response) == (400, "NotSupportedException", ap.NOT_SERVED)


async def test_resource_areas_need_a_basic_sign_in(http: httpx.AsyncClient, switches: None) -> None:
    response = await send(http, "GET", f"/{ORG}/_apis/resourceAreas", {})
    assert response.status_code == 401
