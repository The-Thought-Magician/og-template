"""HTTP APIs (version 2) on our proxy: the name fence of a key with a prefix, the parts that a PATCH
leaves out, the cap on tags, and the automatic deployment that each later change refreshes. The
gateway is switched on here; no address is called."""

import json
from collections.abc import AsyncIterator, Iterator
from urllib.parse import quote

import httpx
import pytest
from fastapi import FastAPI

from app.cloud.auth import add_key
from app.cloud.network import amazon, proxy, settings_amazon
from app.cloud.network.settings_amazon import NetworkSettings

from .conftest import SECRET, Aws
from .network_support import open_aws

JSON = {"content-type": "application/json"}
ADDRESS = "https://8.8.8.8/pets"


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


def error_of(response: httpx.Response) -> str:
    return response.headers.get("x-amzn-errortype", "")


def tags_path(api: str) -> str:
    return f"/v2/tags/{quote(f'arn:aws:apigateway:us-east-1::/apis/{api}', safe='')}"


async def make_api(aws: Aws, name: str = "pets", **extra: object) -> str:
    made = await call(aws, "POST", "/v2/apis", {"Name": name, "ProtocolType": "HTTP", **extra})
    assert made.status_code == 201
    return made.json()["ApiId"]


async def make_integration(aws: Aws, api: str) -> str:
    made = await call(
        aws,
        "POST",
        f"/v2/apis/{api}/integrations",
        {
            "IntegrationType": "HTTP_PROXY",
            "IntegrationMethod": "ANY",
            "IntegrationUri": ADDRESS,
            "PayloadFormatVersion": "2.0",
        },
    )
    assert made.status_code == 201
    return made.json()["IntegrationId"]


async def make_route(aws: Aws, api: str, key: str, target: str) -> str:
    made = await call(
        aws,
        "POST",
        f"/v2/apis/{api}/routes",
        {"RouteKey": key, "Target": f"integrations/{target}"},
    )
    assert made.status_code == 201
    return made.json()["RouteId"]


async def test_an_api_with_more_than_fifty_tags_is_refused(aws: Aws, on: None) -> None:
    tags = {f"key{number}": "value" for number in range(51)}
    refused = await call(
        aws, "POST", "/v2/apis", {"Name": "pets", "ProtocolType": "HTTP", "Tags": tags}
    )
    assert refused.status_code == 400
    assert error_of(refused) == "BadRequestException"


async def test_an_api_outside_the_key_prefix_is_refused_and_one_inside_is_made(
    fenced: Aws, on: None
) -> None:
    outside = await call(fenced, "POST", "/v2/apis", {"Name": "pets", "ProtocolType": "HTTP"})
    assert error_of(outside) == "UnsupportedOperation"
    inside = await call(fenced, "POST", "/v2/apis", {"Name": "app-pets", "ProtocolType": "HTTP"})
    assert inside.status_code == 201
    assert inside.json()["Name"] == "app-pets"


async def test_a_rename_outside_the_key_prefix_is_refused_and_the_name_is_kept(
    fenced: Aws, on: None
) -> None:
    api = await make_api(fenced, "app-shop")
    renamed = await call(fenced, "PATCH", f"/v2/apis/{api}", {"Name": "other"})
    assert error_of(renamed) == "UnsupportedOperation"
    assert (await call(fenced, "GET", f"/v2/apis/{api}")).json()["Name"] == "app-shop"


async def test_a_patch_changes_only_the_parts_it_names(aws: Aws, on: None) -> None:
    made = await call(
        aws,
        "POST",
        "/v2/apis",
        {
            "Name": "pets",
            "ProtocolType": "HTTP",
            "Description": "first",
            "DisableExecuteApiEndpoint": True,
        },
    )
    api = made.json()["ApiId"]
    renamed = await call(aws, "PATCH", f"/v2/apis/{api}", {"Name": "pets2"})
    assert renamed.json()["Name"] == "pets2"
    assert renamed.json()["Description"] == "first"
    assert renamed.json()["DisableExecuteApiEndpoint"] is True
    described = await call(aws, "PATCH", f"/v2/apis/{api}", {"Description": "second"})
    assert described.json()["Name"] == "pets2"
    assert described.json()["DisableExecuteApiEndpoint"] is True
    switched = await call(aws, "PATCH", f"/v2/apis/{api}", {"DisableExecuteApiEndpoint": False})
    assert switched.json()["Name"] == "pets2"
    assert switched.json()["Description"] == "second"
    assert switched.json()["DisableExecuteApiEndpoint"] is False


async def test_a_route_patch_changes_only_the_parts_it_names(aws: Aws, on: None) -> None:
    api = await make_api(aws)
    first = await make_integration(aws, api)
    second = await make_integration(aws, api)
    route = await make_route(aws, api, "GET /pets", first)
    path = f"/v2/apis/{api}/routes/{route}"
    named = await call(aws, "PATCH", path, {"OperationName": "listPets"})
    assert named.status_code == 200
    assert named.json()["RouteKey"] == "GET /pets"
    assert named.json()["Target"] == f"integrations/{first}"
    moved = await call(aws, "PATCH", path, {"Target": f"integrations/{second}"})
    assert moved.json()["Target"] == f"integrations/{second}"
    assert moved.json()["OperationName"] == "listPets"
    assert error_of(await call(aws, "PATCH", path, {"Target": "pets"})) == "BadRequestException"


async def test_each_change_refreshes_the_one_automatic_deployment(aws: Aws, on: None) -> None:
    api = await make_api(aws)
    integration = await make_integration(aws, api)
    route = await make_route(aws, api, "GET /pets", integration)
    made = await call(
        aws, "POST", f"/v2/apis/{api}/stages", {"StageName": "live", "AutoDeploy": True}
    )
    assert made.status_code == 201
    for key in ("GET /cats", "GET /dogs"):
        changed = await call(aws, "PATCH", f"/v2/apis/{api}/routes/{route}", {"RouteKey": key})
        assert changed.status_code == 200
    deployments = (await call(aws, "GET", f"/v2/apis/{api}/deployments")).json()["Items"]
    assert len(deployments) == 1
    assert deployments[0]["AutoDeployed"] is True
    stage = await call(aws, "GET", f"/v2/apis/{api}/stages/live")
    assert stage.json()["DeploymentId"] == deployments[0]["DeploymentId"]


async def test_a_stage_takes_a_deployment_and_then_an_automatic_one(aws: Aws, on: None) -> None:
    api = await make_api(aws)
    integration = await make_integration(aws, api)
    await make_route(aws, api, "GET /pets", integration)
    deployed = await call(aws, "POST", f"/v2/apis/{api}/deployments", {"Description": "first"})
    deployment = deployed.json()["DeploymentId"]
    assert (
        await call(aws, "POST", f"/v2/apis/{api}/stages", {"StageName": "dev"})
    ).status_code == 201
    set_it = await call(aws, "PATCH", f"/v2/apis/{api}/stages/dev", {"DeploymentId": deployment})
    assert set_it.json()["DeploymentId"] == deployment
    automatic = await call(aws, "PATCH", f"/v2/apis/{api}/stages/dev", {"AutoDeploy": True})
    assert automatic.json()["AutoDeploy"] is True
    items = (await call(aws, "GET", f"/v2/apis/{api}/deployments")).json()["Items"]
    auto_id = next(item["DeploymentId"] for item in items if item["AutoDeployed"])
    stage = await call(aws, "GET", f"/v2/apis/{api}/stages/dev")
    assert stage.json()["DeploymentId"] == auto_id


async def test_a_resource_cannot_hold_more_than_fifty_tags(aws: Aws, on: None) -> None:
    api = await make_api(aws)
    full = {f"key{number}": "value" for number in range(50)}
    assert (await call(aws, "POST", tags_path(api), {"Tags": full})).status_code == 201
    more = await call(aws, "POST", tags_path(api), {"Tags": {"extra": "value"}})
    assert error_of(more) == "BadRequestException"
    assert len((await call(aws, "GET", tags_path(api))).json()["Tags"]) == 50


@pytest.mark.parametrize("name", sorted(amazon.TOP_REFUSED))
async def test_every_refused_top_level_part_under_v2_says_why(
    aws: Aws, on: None, name: str
) -> None:
    refused = await call(aws, "GET", f"/v2/{name}")
    assert (refused.status_code, error_of(refused)) == (400, "UnsupportedOperation")


async def test_a_patch_that_names_no_method_keeps_the_integration_method(
    aws: Aws, on: None
) -> None:
    api = await make_api(aws)
    item = await make_integration(aws, api)
    changed = await call(
        aws,
        "PATCH",
        f"/v2/apis/{api}/integrations/{item}",
        {"IntegrationUri": "https://8.8.8.8/other"},
    )
    assert changed.status_code == 200
    assert changed.json()["IntegrationUri"] == "https://8.8.8.8/other"
    assert changed.json()["IntegrationMethod"] == "ANY"
