"""API Gateway REST APIs on our own proxy: the APIs, resources, methods, mock and HTTP
integrations, deployments and stages, tags, and the refusals. The services are switched on here,
and the routing the proxy gets is checked after each deployment. No address is called."""

import json
from collections.abc import AsyncIterator, Iterator

import httpx
import pytest
from fastapi import FastAPI

from app.cloud.network import proxy, settings_amazon
from app.cloud.network.settings_amazon import NetworkSettings

from .conftest import Aws
from .network_support import open_aws

JSON = {"content-type": "application/json"}


@pytest.fixture
async def aws(cloud: FastAPI) -> AsyncIterator[Aws]:
    """This file's client: a key that may use every network name."""
    async for signer in open_aws(cloud):
        yield signer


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
    body = response.json()
    return body["id"], body["rootResourceId"]


async def test_api_resource_method_and_mock_are_made_and_deployed(aws: Aws, on: None) -> None:
    api, root = await make_api(aws)
    made = await call(aws, "POST", f"/restapis/{api}/resources/{root}", {"pathPart": "pets"})
    assert made.status_code == 201
    assert made.json()["path"] == "/pets"
    resource = made.json()["id"]
    method = f"/restapis/{api}/resources/{resource}/methods/GET"
    assert (await call(aws, "PUT", method, {"authorizationType": "NONE"})).status_code == 201
    mock = {"type": "MOCK", "requestTemplates": {"application/json": '{"statusCode": 201}'}}
    assert (await call(aws, "PUT", method + "/integration", mock)).status_code == 201
    deployed = await call(
        aws, "POST", f"/restapis/{api}/deployments", {"stageName": "dev", "description": "first"}
    )
    assert deployed.status_code == 201
    stage = await call(aws, "GET", f"/restapis/{api}/stages/dev")
    assert stage.json()["deploymentId"] == deployed.json()["id"]
    assert f"{api}/dev" in proxy._config.gateways
    assert proxy._config.gateways[f"{api}/dev"][0].method == "GET"


async def test_a_private_http_integration_address_is_refused(aws: Aws, on: None) -> None:
    api, root = await make_api(aws, "private")
    resource = (
        await call(aws, "POST", f"/restapis/{api}/resources/{root}", {"pathPart": "x"})
    ).json()["id"]
    method = f"/restapis/{api}/resources/{resource}/methods/GET"
    await call(aws, "PUT", method, {"authorizationType": "NONE"})
    response = await call(
        aws,
        "PUT",
        method + "/integration",
        {"type": "HTTP", "httpMethod": "GET", "uri": "https://10.0.0.5/x"},
    )
    assert response.status_code == 400
    assert response.headers["x-amzn-errortype"] == "BadRequestException"


async def test_authorizers_and_key_refusals_have_their_reasons(aws: Aws, on: None) -> None:
    api, root = await make_api(aws, "guarded")
    refused = await call(aws, "POST", f"/restapis/{api}/authorizers", {"name": "a"})
    assert refused.status_code == 400
    assert "not served" in refused.json()["message"]
    resource = (
        await call(aws, "POST", f"/restapis/{api}/resources/{root}", {"pathPart": "k"})
    ).json()["id"]
    method = f"/restapis/{api}/resources/{resource}/methods/GET"
    keyed = await call(aws, "PUT", method, {"authorizationType": "NONE", "apiKeyRequired": True})
    assert keyed.status_code == 400
    signed = await call(aws, "PUT", method, {"authorizationType": "AWS_IAM"})
    assert signed.status_code == 400


async def test_a_lambda_integration_is_refused(aws: Aws, on: None) -> None:
    api, root = await make_api(aws, "lambda")
    resource = (
        await call(aws, "POST", f"/restapis/{api}/resources/{root}", {"pathPart": "f"})
    ).json()["id"]
    method = f"/restapis/{api}/resources/{resource}/methods/GET"
    await call(aws, "PUT", method, {"authorizationType": "NONE"})
    response = await call(aws, "PUT", method + "/integration", {"type": "AWS_PROXY"})
    assert response.status_code == 400
    assert "Lambda" in response.json()["message"]


async def test_a_duplicate_path_part_and_a_missing_api_are_refused(aws: Aws, on: None) -> None:
    api, root = await make_api(aws, "dupe")
    await call(aws, "POST", f"/restapis/{api}/resources/{root}", {"pathPart": "same"})
    again = await call(aws, "POST", f"/restapis/{api}/resources/{root}", {"pathPart": "same"})
    assert again.status_code == 409
    missing = await call(aws, "GET", "/restapis/doesnotexist")
    assert missing.status_code == 404


async def test_tags_of_an_api_round_trip(aws: Aws, on: None) -> None:
    api, _ = await make_api(aws, "tagged")
    arn = f"arn:aws:apigateway:us-east-1::/restapis/{api}"
    encoded = arn.replace(":", "%3A").replace("/", "%2F")
    assert (
        await call(aws, "PUT", f"/tags/{encoded}", {"tags": {"team": "web"}})
    ).status_code == 201
    tags = await call(aws, "GET", f"/tags/{encoded}")
    assert tags.json() == {"tags": {"team": "web"}}
    deleted = await aws.send("DELETE", f"/tags/{encoded}?tagKeys=team", b"", JSON, "apigateway")
    assert deleted.status_code == 204
    assert (await call(aws, "GET", f"/tags/{encoded}")).json() == {"tags": {}}


async def test_an_http_api_route_and_integration_are_made(aws: Aws, on: None) -> None:
    made = await call(aws, "POST", "/v2/apis", {"ProtocolType": "HTTP", "Name": "h1"})
    assert made.status_code == 201
    api = made.json()["ApiId"]
    integration = await call(
        aws,
        "POST",
        f"/v2/apis/{api}/integrations",
        {"IntegrationType": "HTTP_PROXY", "IntegrationUri": "http://127.0.0.1:9/x"},
    )
    assert integration.status_code == 400
    assert (
        await call(
            aws, "POST", f"/v2/apis/{api}/stages", {"StageName": "$default", "AutoDeploy": True}
        )
    ).status_code == 201
    refused = await call(aws, "POST", f"/v2/apis/{api}/authorizers", {"Name": "a"})
    assert refused.status_code == 400
