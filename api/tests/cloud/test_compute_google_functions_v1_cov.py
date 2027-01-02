"""Cloud Functions 1st gen through the app's HTTP door: the list and its pages, the names a key may
use, the limits of a create, a change by update mask, the calls the route refuses, and a deploy
whose box is refused. The runner and the fake driver are those of the 1st gen HTTP tests.
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from typing import Any, cast

import httpx
import pytest
from fastapi import FastAPI

from app.cloud import auth
from app.cloud.auth import Caller
from app.cloud.call import Refused
from app.cloud.compute import google_functions_v1 as gen1
from app.cloud.compute import google_gen1_handoff as handoff
from app.cloud.compute.google_gen1_runner import Gen1Runner
from app.cloud.compute.settings_google_functions import GoogleFunctionsSettings
from app.cloud.containers import ContainerError
from app.cloud.containers.driver import ContainerDriver, JobResult

from .containers_support import settings as container_settings
from .test_compute_google_gen1_http import (  # noqa: F401
    FakeDriver,
    Held,
    body_of,
    box,
    create,
    get_fn,
    http,
    on,
    refusal,
    region,
    signed_in,
    upload,
)
from .test_topics_google import app  # noqa: F401


async def deploy_named(http: httpx.AsyncClient, region: str, box: Held, name: str) -> None:
    url = await upload(http, region)
    body = body_of(region, url)
    body["name"] = f"projects/p1/locations/{region}/functions/{name}"
    assert (await create(http, region, body)).status_code == 200
    await box.drain()


def names_of(answer: dict[str, Any]) -> list[str]:
    return [item["name"].rsplit("/", 1)[1] for item in answer["functions"]]


@pytest.fixture
async def refusing(app: FastAPI, tmp_path: Any) -> AsyncIterator[Held]:
    """A box whose container service is full: every deploy's volume is refused."""

    class Full(FakeDriver):
        async def volume_create(self, name: str, size_mb: int) -> None:
            raise ContainerError("The container service is full.")

    driver = Full(container_settings(container_files_dir=str(tmp_path)), JobResult(0, "", False))
    runner = Gen1Runner(
        app.state.sessions,
        cast(ContainerDriver, driver),
        GoogleFunctionsSettings(google_functions_runtimes={"python312": "python:3.12-slim"}),
    )
    held = Held(runner, driver)
    handoff.set_runner(held)
    yield held
    handoff.set_runner(None)


@pytest.fixture
def no_prefix(monkeypatch: pytest.MonkeyPatch) -> None:
    """A key with no function prefix: it may not make a function or upload a source."""

    async def caller(call: Any, api: str = "cloudfunctions") -> Caller:
        return Caller(key_id="test", queue_prefix="", group_prefix=None, function_prefix=None)

    monkeypatch.setattr(auth, "google_caller", caller)


# The list ----------------------------------------------------------------------------------------


async def test_the_list_pages_the_functions_by_a_token(
    http: httpx.AsyncClient, region: str, on: None, signed_in: None, box: Held
) -> None:
    await deploy_named(http, region, box, "fn-one")
    await deploy_named(http, region, box, "fn-two")
    base = f"/v1/projects/p1/locations/{region}/functions"
    whole = (await http.get(base)).json()
    assert names_of(whole) == ["fn-one", "fn-two"]
    assert "nextPageToken" not in whole
    first = (await http.get(base, params={"pageSize": "1"})).json()
    assert names_of(first) == ["fn-one"]
    second = await http.get(base, params={"pageSize": "1", "pageToken": first["nextPageToken"]})
    assert names_of(second.json()) == ["fn-two"]
    assert "nextPageToken" not in second.json()


@pytest.mark.parametrize(
    "query",
    [{"pageSize": "0"}, {"pageSize": "many"}, {"pageToken": "soon"}, {"pageToken": "9"}],
)
async def test_a_list_with_a_page_size_or_token_that_is_not_one_is_refused(
    http: httpx.AsyncClient, region: str, on: None, signed_in: None, query: dict[str, str]
) -> None:
    response = await http.get(f"/v1/projects/p1/locations/{region}/functions", params=query)
    assert refusal(response) == (400, "INVALID_ARGUMENT")


# Create ------------------------------------------------------------------------------------------


async def test_a_create_whose_name_is_not_a_function_name_is_refused(
    http: httpx.AsyncClient, region: str, on: None, signed_in: None
) -> None:
    for name in ("fn-one", f"projects/p1/locations/{region}/functions/fn-one/extra"):
        response = await http.post(
            f"/v1/projects/p1/locations/{region}/functions", json={"name": name}
        )
        assert refusal(response) == (400, "INVALID_ARGUMENT")


async def test_a_function_that_already_exists_is_not_made_again(
    http: httpx.AsyncClient, region: str, on: None, signed_in: None, box: Held
) -> None:
    await deploy_named(http, region, box, "fn-one")
    url = await upload(http, region)
    assert refusal(await create(http, region, body_of(region, url))) == (409, "ALREADY_EXISTS")


async def test_a_key_may_not_make_a_function_outside_its_prefix(
    http: httpx.AsyncClient, region: str, on: None, signed_in: None
) -> None:
    body = body_of(region, "http://test/unused")
    body["name"] = f"projects/p1/locations/{region}/functions/zz-one"
    assert refusal(await create(http, region, body)) == (403, "PERMISSION_DENIED")


async def test_a_key_with_no_prefix_may_not_make_a_function(
    http: httpx.AsyncClient, region: str, on: None, no_prefix: None
) -> None:
    body = body_of(region, "http://test/unused")
    assert refusal(await create(http, region, body)) == (403, "PERMISSION_DENIED")


async def test_a_location_with_as_many_functions_as_allowed_refuses_one_more(
    http: httpx.AsyncClient,
    region: str,
    on: None,
    signed_in: None,
    box: Held,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("GOOGLE_FUNCTIONS_MAX_FUNCTIONS", "1")
    await deploy_named(http, region, box, "fn-one")
    url = await upload(http, region)
    body = body_of(region, url)
    body["name"] = f"projects/p1/locations/{region}/functions/fn-two"
    assert refusal(await create(http, region, body)) == (429, "RESOURCE_EXHAUSTED")


async def test_a_source_that_a_function_already_uses_is_refused_for_another(
    http: httpx.AsyncClient, region: str, on: None, signed_in: None, box: Held
) -> None:
    url = await upload(http, region)
    assert (await create(http, region, body_of(region, url))).status_code == 200
    await box.drain()
    body = body_of(region, url)
    body["name"] = f"projects/p1/locations/{region}/functions/fn-two"
    assert refusal(await create(http, region, body)) == (400, "FAILED_PRECONDITION")


async def test_a_function_keeps_the_environment_variables_it_is_sent(
    http: httpx.AsyncClient, region: str, on: None, signed_in: None, box: Held
) -> None:
    url = await upload(http, region)
    body = body_of(region, url)
    body["environmentVariables"] = {"GREETING": "hello"}
    assert (await create(http, region, body)).status_code == 200
    await box.drain()
    assert (await get_fn(http, region)).json()["environmentVariables"] == {"GREETING": "hello"}


@pytest.mark.parametrize(
    ("edit", "status", "code"),
    [
        (lambda body: body.update(maxInstances=-1), 400, "INVALID_ARGUMENT"),
        (lambda body: body.update(minInstances=True), 400, "INVALID_ARGUMENT"),
        (lambda body: body.update(ingressSettings="INTERNAL_ONLY"), 501, "UNIMPLEMENTED"),
        (lambda body: body.update(httpsTrigger={"securityLevel": "OPEN"}), 400, "INVALID_ARGUMENT"),
    ],
)
async def test_a_create_with_a_field_out_of_its_limits_is_refused_and_makes_nothing(
    http: httpx.AsyncClient,
    region: str,
    on: None,
    signed_in: None,
    edit: Any,
    status: int,
    code: str,
) -> None:
    body = body_of(region, await upload(http, region))
    edit(body)
    assert refusal(await create(http, region, body)) == (status, code)
    assert (await get_fn(http, region)).status_code == 404


def test_a_function_body_that_is_not_an_object_is_refused() -> None:
    with pytest.raises(Refused) as refused:
        gen1.checked("fn-one", GoogleFunctionsSettings(), full=False)
    assert refused.value.code == "INVALID_ARGUMENT"


def test_an_event_trigger_that_is_not_an_object_is_refused() -> None:
    with pytest.raises(Refused) as refused:
        gen1.checked({"eventTrigger": "topic"}, GoogleFunctionsSettings(), full=False)
    assert refused.value.code == "INVALID_ARGUMENT"
    assert refused.value.message == "eventTrigger is an object."


# Change ------------------------------------------------------------------------------------------


async def test_a_change_whose_body_is_not_an_object_is_refused(
    http: httpx.AsyncClient, region: str, on: None, signed_in: None, box: Held
) -> None:
    await deploy_named(http, region, box, "fn-one")
    response = await http.patch(
        f"/v1/projects/p1/locations/{region}/functions/fn-one", json=["description"]
    )
    assert refusal(response) == (400, "INVALID_ARGUMENT")


async def test_a_change_by_update_mask_sets_the_named_field_and_drops_it_when_it_is_not_sent(
    http: httpx.AsyncClient, region: str, on: None, signed_in: None, box: Held
) -> None:
    url = await upload(http, region)
    body = body_of(region, url)
    body["description"] = "first"
    assert (await create(http, region, body)).status_code == 200
    await box.drain()
    path = f"/v1/projects/p1/locations/{region}/functions/fn-one"
    changed = await http.patch(
        path, params={"updateMask": "description"}, json={"description": "second"}
    )
    assert changed.status_code == 200, changed.text
    await box.drain()
    assert (await get_fn(http, region)).json()["description"] == "second"
    dropped = await http.patch(path, params={"updateMask": "description"}, json={})
    assert dropped.status_code == 200, dropped.text
    await box.drain()
    assert "description" not in (await get_fn(http, region)).json()


async def test_a_change_that_names_the_runtime_is_refused_with_what_to_do(
    http: httpx.AsyncClient, region: str, on: None, signed_in: None, box: Held
) -> None:
    await deploy_named(http, region, box, "fn-one")
    response = await http.patch(
        f"/v1/projects/p1/locations/{region}/functions/fn-one",
        params={"updateMask": "runtime"},
        json={"runtime": "go121"},
    )
    assert refusal(response) == (501, "UNIMPLEMENTED")
    assert "deploy it again" in response.json()["error"]["message"]


# Upload URL --------------------------------------------------------------------------------------


async def test_an_upload_url_with_a_kms_key_is_refused(
    http: httpx.AsyncClient, region: str, on: None, signed_in: None
) -> None:
    response = await http.post(
        f"/v1/projects/p1/locations/{region}/functions:generateUploadUrl",
        json={"kmsKeyName": "key-one"},
    )
    assert refusal(response) == (501, "UNIMPLEMENTED")


async def test_an_upload_url_is_refused_for_a_key_with_no_prefix(
    http: httpx.AsyncClient, region: str, on: None, no_prefix: None
) -> None:
    response = await http.post(
        f"/v1/projects/p1/locations/{region}/functions:generateUploadUrl", json={}
    )
    assert refusal(response) == (403, "PERMISSION_DENIED")


# Routes the 1st gen API does not have ------------------------------------------------------------


@pytest.mark.parametrize(
    ("method", "path", "status", "code"),
    [
        ("GET", "functions/fn-one:weird", 404, "NOT_FOUND"),
        ("PUT", "functions/fn-one", 404, "NOT_FOUND"),
        ("GET", "functions:generateUploadUrl", 404, "NOT_FOUND"),
        ("GET", "functions/fn-one/extra", 404, "NOT_FOUND"),
        ("GET", "functions:generateUploadUrl/extra", 404, "NOT_FOUND"),
        ("GET", "functions/fn-one:getIamPolicy", 501, "UNIMPLEMENTED"),
    ],
)
async def test_a_1st_gen_call_the_route_does_not_have_is_refused(
    http: httpx.AsyncClient,
    region: str,
    on: None,
    signed_in: None,
    method: str,
    path: str,
    status: int,
    code: str,
) -> None:
    response = await http.request(method, f"/v1/projects/p1/locations/{region}/{path}")
    assert refusal(response) == (status, code)


# A deploy whose box is refused -------------------------------------------------------------------


async def test_a_deploy_the_box_refuses_ends_its_operation_with_the_sentence(
    http: httpx.AsyncClient, region: str, on: None, signed_in: None, refusing: Held
) -> None:
    url = await upload(http, region)
    made = await create(http, region, body_of(region, url))
    assert made.status_code == 200, made.text
    await refusing.drain()
    op_id = made.json()["name"].rsplit("/", 1)[1]
    done = await http.get(
        f"/v1/projects/p1/locations/{region}/operations/{op_id}",
        headers={"host": "cloudfunctions.localhost"},
    )
    assert done.json()["done"] is True
    assert done.json()["error"] == {
        "code": 13,
        "message": "The container service is full.",
        "details": [],
    }
    assert (await get_fn(http, region)).json()["status"] == "FAILED"
