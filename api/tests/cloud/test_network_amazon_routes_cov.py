"""What the proxy is given after a deployment: the answer of a mock, the address a REST or HTTP
integration forwards to, the routes a route without a target or a default route gets, and the
stages that have no deployment yet. The gateway is switched on here; no address is called, and
each test reads the routing the proxy was given."""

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


async def rest_method(aws: Aws) -> tuple[str, str]:
    """A REST API with a GET method on /pets: the method path and the API id."""
    made = await call(aws, "POST", "/restapis", {"name": "shop"})
    api, root = made.json()["id"], made.json()["rootResourceId"]
    resource = await call(aws, "POST", f"/restapis/{api}/resources/{root}", {"pathPart": "pets"})
    method = f"/restapis/{api}/resources/{resource.json()['id']}/methods/GET"
    assert (await call(aws, "PUT", method, {"authorizationType": "NONE"})).status_code == 201
    return method, api


def route_of(api: str, stage: str) -> tuple[proxy.Route, ...]:
    return proxy._config.gateways[f"{api}/{stage}"]


async def test_a_mock_without_a_status_in_its_template_answers_200_with_no_body(
    aws: Aws, on: None
) -> None:
    method, api = await rest_method(aws)
    mock = {"type": "MOCK", "requestTemplates": {"application/json": "{}"}}
    assert (await call(aws, "PUT", method + "/integration", mock)).status_code == 201
    await call(aws, "POST", f"/restapis/{api}/deployments", {"stageName": "dev"})
    (route,) = route_of(api, "dev")
    assert route.action == proxy.Fixed(200, b"", "application/json")


async def test_a_mock_takes_the_first_status_found_in_its_templates(aws: Aws, on: None) -> None:
    method, api = await rest_method(aws)
    mock = {
        "type": "MOCK",
        "requestTemplates": {
            "text/plain": "no status here",
            "application/json": '{"statusCode": 404}',
        },
    }
    assert (await call(aws, "PUT", method + "/integration", mock)).status_code == 201
    await call(aws, "POST", f"/restapis/{api}/deployments", {"stageName": "dev"})
    (route,) = route_of(api, "dev")
    assert isinstance(route.action, proxy.Fixed) and route.action.status == 404


async def test_a_rest_http_integration_forwards_to_its_address(aws: Aws, on: None) -> None:
    method, api = await rest_method(aws)
    forward = {"type": "HTTP_PROXY", "httpMethod": "ANY", "uri": "https://8.8.8.8/pets"}
    assert (await call(aws, "PUT", method + "/integration", forward)).status_code == 201
    await call(aws, "POST", f"/restapis/{api}/deployments", {"stageName": "dev"})
    (route,) = route_of(api, "dev")
    assert route.action == proxy.Forward(("https://8.8.8.8/pets",), append=False)


async def test_an_http_route_without_a_target_answers_500(aws: Aws, on: None) -> None:
    api = (await call(aws, "POST", "/v2/apis", {"Name": "pets", "ProtocolType": "HTTP"})).json()[
        "ApiId"
    ]
    made = await call(aws, "POST", f"/v2/apis/{api}/routes", {"RouteKey": "GET /pets"})
    assert made.status_code == 201
    await call(aws, "POST", f"/v2/apis/{api}/deployments", {"Description": "first"})
    dep = (await call(aws, "GET", f"/v2/apis/{api}/deployments")).json()["Items"][0]
    await call(
        aws,
        "POST",
        f"/v2/apis/{api}/stages",
        {"StageName": "live", "DeploymentId": dep["DeploymentId"]},
    )
    (route,) = route_of(api, "live")
    assert isinstance(route.action, proxy.Fixed) and route.action.status == 500


async def test_a_default_route_catches_every_path_under_any_method(aws: Aws, on: None) -> None:
    api = (await call(aws, "POST", "/v2/apis", {"Name": "pets", "ProtocolType": "HTTP"})).json()[
        "ApiId"
    ]
    integration = (
        await call(
            aws,
            "POST",
            f"/v2/apis/{api}/integrations",
            {
                "IntegrationType": "HTTP_PROXY",
                "IntegrationMethod": "ANY",
                "IntegrationUri": "https://8.8.8.8/pets",
                "PayloadFormatVersion": "2.0",
            },
        )
    ).json()["IntegrationId"]
    routed = {"RouteKey": "$default", "Target": f"integrations/{integration}"}
    assert (await call(aws, "POST", f"/v2/apis/{api}/routes", routed)).status_code == 201
    await call(aws, "POST", f"/v2/apis/{api}/deployments", {"Description": "first"})
    dep = (await call(aws, "GET", f"/v2/apis/{api}/deployments")).json()["Items"][0]
    await call(
        aws,
        "POST",
        f"/v2/apis/{api}/stages",
        {"StageName": "live", "DeploymentId": dep["DeploymentId"]},
    )
    (route,) = route_of(api, "live")
    assert (route.method, route.template) == ("ANY", "/{proxy+}")
    assert route.action == proxy.Forward(("https://8.8.8.8/pets",), append=False)


async def test_a_stage_without_a_deployment_routes_nothing(aws: Aws, on: None) -> None:
    api = (await call(aws, "POST", "/v2/apis", {"Name": "pets", "ProtocolType": "HTTP"})).json()[
        "ApiId"
    ]
    await call(aws, "POST", f"/v2/apis/{api}/routes", {"RouteKey": "GET /pets"})
    await call(aws, "POST", f"/v2/apis/{api}/deployments", {"Description": "first"})
    made = await call(aws, "POST", f"/v2/apis/{api}/stages", {"StageName": "idle"})
    assert made.status_code == 201
    await call(aws, "POST", f"/v2/apis/{api}/deployments", {"Description": "second"})
    assert f"{api}/idle" not in proxy._config.gateways
