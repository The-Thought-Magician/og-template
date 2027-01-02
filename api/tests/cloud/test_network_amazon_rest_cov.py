"""REST APIs on our proxy: the bodies and patch lists that are refused, the name fence of a key with
a prefix, the limits on templates, variables and tags, and the parts of a method that a change
leaves alone. The gateway is switched on here; no address is called."""

import json
from collections.abc import AsyncIterator, Iterator
from urllib.parse import quote

import httpx
import pytest
from fastapi import FastAPI

from app.cloud.auth import add_key
from app.cloud.network import proxy, settings_amazon
from app.cloud.network.settings_amazon import NetworkSettings

from .conftest import SECRET, Aws
from .network_support import open_aws

JSON = {"content-type": "application/json"}


@pytest.fixture
async def aws(cloud: FastAPI) -> AsyncIterator[Aws]:
    """This file's client: a key that may use every network name."""
    async for signer in open_aws(cloud):
        yield signer


@pytest.fixture
async def fenced(cloud: FastAPI) -> AsyncIterator[Aws]:
    """A key whose network prefix is `app-`: it may use only the names that start with it."""
    async with cloud.state.sessions.begin() as session:
        await add_key(
            session, SECRET, None, None, "fence-key", "fence-secret", network_prefix="app-"
        )
    transport = httpx.ASGITransport(cloud)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as http:
        yield Aws(http, "fence-key", "fence-secret")


@pytest.fixture
def on(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    monkeypatch.setattr(
        settings_amazon,
        "network_settings",
        lambda: NetworkSettings(
            network_gateways_enabled=True,
            network_balancers_enabled=False,
            network_dns_enabled=False,
            network_certificates_enabled=False,
        ),
    )
    yield
    proxy.apply(proxy.Config())


async def call(aws: Aws, method: str, path: str, body: object = None) -> httpx.Response:
    raw = json.dumps(body).encode() if body is not None else b""
    return await aws.send(method, path, raw, JSON, "apigateway")


async def make_api(aws: Aws, name: str = "shop") -> tuple[str, str]:
    response = await call(aws, "POST", "/restapis", {"name": name})
    assert response.status_code == 201
    return response.json()["id"], response.json()["rootResourceId"]


async def make_method_with_mock(aws: Aws, api: str, root: str) -> str:
    """A GET method with a mock integration on a new resource; returns the resource id."""
    resource = (
        await call(aws, "POST", f"/restapis/{api}/resources/{root}", {"pathPart": "pets"})
    ).json()["id"]
    method = f"/restapis/{api}/resources/{resource}/methods/GET"
    assert (await call(aws, "PUT", method, {"authorizationType": "NONE"})).status_code == 201
    mock = {"type": "MOCK", "requestTemplates": {"application/json": '{"statusCode": 200}'}}
    assert (await call(aws, "PUT", method + "/integration", mock)).status_code == 201
    return resource


async def test_a_body_that_is_not_a_json_object_is_refused(aws: Aws, on: None) -> None:
    broken = await aws.send("POST", "/restapis", b"{", JSON, "apigateway")
    assert broken.status_code == 400
    assert broken.json()["message"] == "The request body is not a JSON object."
    assert (await call(aws, "POST", "/restapis", [1, 2])).status_code == 400


async def test_a_patch_list_with_a_bad_op_or_no_path_is_refused(aws: Aws, on: None) -> None:
    api, _ = await make_api(aws)
    bad_op = {"patchOperations": [{"op": "explode", "path": "/name", "value": "x"}]}
    assert (await call(aws, "PATCH", f"/restapis/{api}", bad_op)).status_code == 400
    no_path = {"patchOperations": [{"op": "replace", "value": "x"}]}
    assert (await call(aws, "PATCH", f"/restapis/{api}", no_path)).status_code == 400
    assert (await call(aws, "GET", f"/restapis/{api}")).json()["name"] == "shop"


async def test_a_description_that_is_not_text_is_refused(aws: Aws, on: None) -> None:
    refused = await call(aws, "POST", "/restapis", {"name": "shop", "description": 5})
    assert refused.status_code == 400
    assert "description" in refused.text


async def test_a_rename_outside_the_key_prefix_is_refused_and_the_name_is_kept(
    fenced: Aws, on: None
) -> None:
    api, _ = await make_api(fenced, "app-shop")
    patch = {"patchOperations": [{"op": "replace", "path": "/name", "value": "other"}]}
    refused = await call(fenced, "PATCH", f"/restapis/{api}", patch)
    assert refused.status_code == 400
    assert (await call(fenced, "GET", f"/restapis/{api}")).json()["name"] == "app-shop"


async def test_a_resource_patch_can_only_replace_its_path_part(aws: Aws, on: None) -> None:
    api, root = await make_api(aws)
    resource = (
        await call(aws, "POST", f"/restapis/{api}/resources/{root}", {"pathPart": "pets"})
    ).json()["id"]
    added = {"patchOperations": [{"op": "add", "path": "/pathPart", "value": "cats"}]}
    refused = await call(aws, "PATCH", f"/restapis/{api}/resources/{resource}", added)
    assert refused.status_code == 400
    assert (await call(aws, "GET", f"/restapis/{api}/resources/{resource}")).json()[
        "pathPart"
    ] == "pets"


async def test_a_method_read_shows_the_integration_it_has(aws: Aws, on: None) -> None:
    api, root = await make_api(aws)
    resource = await make_method_with_mock(aws, api, root)
    read = await call(aws, "GET", f"/restapis/{api}/resources/{resource}/methods/GET")
    assert read.status_code == 200
    assert read.json()["methodIntegration"]["type"] == "MOCK"


async def test_a_method_of_an_unknown_resource_is_not_found(aws: Aws, on: None) -> None:
    api, _ = await make_api(aws)
    missing = await call(aws, "GET", f"/restapis/{api}/resources/nothere/methods/GET")
    assert missing.status_code == 404
    assert missing.json()["message"] == "Invalid Resource identifier specified"


async def test_a_method_patch_accepts_no_authorization_and_keeps_the_rest(
    aws: Aws, on: None
) -> None:
    api, root = await make_api(aws)
    resource = await make_method_with_mock(aws, api, root)
    method = f"/restapis/{api}/resources/{resource}/methods/GET"
    named = {"patchOperations": [{"op": "replace", "path": "/authorizationType", "value": "NONE"}]}
    patched = await call(aws, "PATCH", method, named)
    assert patched.status_code == 200
    assert patched.json()["authorizationType"] == "NONE"
    assert patched.json()["methodIntegration"]["type"] == "MOCK"


async def test_an_integration_template_map_is_checked_in_count_and_text(aws: Aws, on: None) -> None:
    api, root = await make_api(aws)
    resource = (
        await call(aws, "POST", f"/restapis/{api}/resources/{root}", {"pathPart": "pets"})
    ).json()["id"]
    method = f"/restapis/{api}/resources/{resource}/methods/GET"
    assert (await call(aws, "PUT", method, {"authorizationType": "NONE"})).status_code == 201
    crowded = {"type": "MOCK", "requestTemplates": {f"type/{n}": "x" for n in range(21)}}
    assert (await call(aws, "PUT", method + "/integration", crowded)).status_code == 400
    not_text = {"type": "MOCK", "requestTemplates": {"application/json": 5}}
    assert (await call(aws, "PUT", method + "/integration", not_text)).status_code == 400


async def test_an_integration_response_that_is_not_there_is_not_found(aws: Aws, on: None) -> None:
    api, root = await make_api(aws)
    resource = await make_method_with_mock(aws, api, root)
    path = f"/restapis/{api}/resources/{resource}/methods/GET/integration/responses/200"
    missing = await call(aws, "DELETE", path)
    assert missing.status_code == 404
    assert missing.json()["message"] == "Invalid Integration Response status code specified"


async def test_a_stage_takes_at_most_one_hundred_variables(aws: Aws, on: None) -> None:
    api, root = await make_api(aws)
    await make_method_with_mock(aws, api, root)
    deployed = await call(
        aws, "POST", f"/restapis/{api}/deployments", {"stageName": "dev", "description": "first"}
    )
    assert deployed.status_code == 201
    deployment = deployed.json()["id"]
    crowded = {f"v{number}": "x" for number in range(101)}
    refused = await call(
        aws,
        "POST",
        f"/restapis/{api}/stages",
        {"stageName": "prod", "deploymentId": deployment, "variables": crowded},
    )
    assert refused.status_code == 400
    made = await call(
        aws,
        "POST",
        f"/restapis/{api}/stages",
        {"stageName": "prod", "deploymentId": deployment, "variables": {"a": "1"}},
    )
    assert made.status_code == 201


async def test_a_resource_holds_at_most_fifty_tags_across_puts(aws: Aws, on: None) -> None:
    api, _ = await make_api(aws)
    path = f"/tags/{quote(f'arn:aws:apigateway:us-east-1::/restapis/{api}', safe='')}"
    full = {f"k{number}": "v" for number in range(50)}
    assert (await call(aws, "PUT", path, {"tags": full})).status_code == 201
    more = await call(aws, "PUT", path, {"tags": {"extra": "v"}})
    assert more.status_code == 400
    assert len((await call(aws, "GET", path)).json()["tags"]) == 50
