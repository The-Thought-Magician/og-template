"""API Gateway HTTP APIs (version 2) on our proxy, every operation over HTTP to the database: APIs
and their paging, routes, integrations, stages, deployments and tags, with the refusal of each
part this server does not serve. The gateway is switched on here; no address is called."""

import json
from collections.abc import AsyncIterator, Iterator
from urllib.parse import quote

import httpx
import pytest
from fastapi import FastAPI

from app.cloud.network import amazon, proxy, settings_amazon
from app.cloud.network.settings_amazon import NetworkSettings

from .conftest import Aws
from .network_support import open_aws

JSON = {"content-type": "application/json"}
ADDRESS = "https://8.8.8.8/pets"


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


def error_of(response: httpx.Response) -> str:
    return response.headers.get("x-amzn-errortype", "")


async def make_api(aws: Aws, name: str = "pets") -> str:
    made = await call(aws, "POST", "/v2/apis", {"Name": name, "ProtocolType": "HTTP"})
    assert made.status_code == 201
    return made.json()["ApiId"]


async def make_integration(aws: Aws, api: str, uri: str = ADDRESS) -> str:
    made = await call(
        aws,
        "POST",
        f"/v2/apis/{api}/integrations",
        {
            "IntegrationType": "HTTP_PROXY",
            "IntegrationMethod": "ANY",
            "IntegrationUri": uri,
            "PayloadFormatVersion": "2.0",
        },
    )
    assert made.status_code == 201
    return made.json()["IntegrationId"]


async def make_route(aws: Aws, api: str, key: str, target: str | None = None) -> str:
    body: dict[str, object] = {"RouteKey": key}
    if target is not None:
        body["Target"] = f"integrations/{target}"
    made = await call(aws, "POST", f"/v2/apis/{api}/routes", body)
    assert made.status_code == 201
    return made.json()["RouteId"]


async def test_an_http_api_is_made_read_changed_and_deleted(aws: Aws, on: None) -> None:
    made = await call(
        aws,
        "POST",
        "/v2/apis",
        {
            "Name": "pets",
            "ProtocolType": "HTTP",
            "Description": "the pets",
            "Tags": {"env": "dev"},
        },
    )
    assert made.status_code == 201
    api = made.json()["ApiId"]
    assert made.json()["ProtocolType"] == "HTTP"
    assert made.json()["Tags"] == {"env": "dev"}
    assert (await call(aws, "GET", f"/v2/apis/{api}")).json()["Name"] == "pets"
    changed = await call(
        aws,
        "PATCH",
        f"/v2/apis/{api}",
        {
            "Name": "pets2",
            "Description": "",
            "DisableExecuteApiEndpoint": True,
        },
    )
    assert changed.json()["Name"] == "pets2"
    assert changed.json()["Description"] is None
    assert changed.json()["DisableExecuteApiEndpoint"] is True
    assert (await call(aws, "DELETE", f"/v2/apis/{api}")).status_code == 204
    assert error_of(await call(aws, "GET", f"/v2/apis/{api}")) == "NotFoundException"


@pytest.mark.parametrize(
    ("body", "expected"),
    [
        ({"Name": "x", "ProtocolType": "WEBSOCKET"}, "UnsupportedOperation"),
        (
            {"Name": "x", "ProtocolType": "HTTP", "CorsConfiguration": {"AllowOrigins": ["*"]}},
            "UnsupportedOperation",
        ),
        (
            {"Name": "x", "ProtocolType": "HTTP", "IpAddressType": "dualstack"},
            "UnsupportedOperation",
        ),
        (
            {"Name": "x", "ProtocolType": "HTTP", "Target": "https://example.invalid/x"},
            "UnsupportedOperation",
        ),
        ({"ProtocolType": "HTTP"}, "ValidationError"),
        ({"Name": "x\u0000", "ProtocolType": "HTTP"}, "ValidationError"),
    ],
)
async def test_an_http_api_of_another_kind_is_refused(
    aws: Aws,
    on: None,
    body: dict[str, object],
    expected: str,
) -> None:
    assert error_of(await call(aws, "POST", "/v2/apis", body)) == expected


async def test_http_apis_are_listed_in_pages(aws: Aws, on: None) -> None:
    for name in ("a-api", "b-api", "c-api"):
        await make_api(aws, name)
    first = await call(aws, "GET", "/v2/apis?maxResults=2")
    assert first.status_code == 200
    assert len(first.json()["Items"]) == 2
    token = quote(first.json()["NextToken"], safe="")
    rest = await call(aws, "GET", f"/v2/apis?maxResults=2&nextToken={token}")
    assert len(rest.json()["Items"]) == 1
    assert "NextToken" not in rest.json()
    assert (
        error_of(await call(aws, "GET", "/v2/apis?nextToken=not-a-token"))
        == "InvalidNextTokenException"
    )


async def test_a_missing_http_api_is_not_found(aws: Aws, on: None) -> None:
    assert error_of(await call(aws, "GET", "/v2/apis/nothere1")) == "NotFoundException"
    assert (
        error_of(await call(aws, "PATCH", "/v2/apis/nothere1", {"Name": "x"}))
        == "NotFoundException"
    )


async def test_an_integration_is_made_read_changed_and_deleted(aws: Aws, on: None) -> None:
    api = await make_api(aws)
    item = await make_integration(aws, api)
    got = await call(aws, "GET", f"/v2/apis/{api}/integrations/{item}")
    assert got.json()["IntegrationUri"] == ADDRESS
    changed = await call(
        aws,
        "PATCH",
        f"/v2/apis/{api}/integrations/{item}",
        {
            "IntegrationUri": "https://8.8.8.8/other",
            "IntegrationMethod": "GET",
        },
    )
    assert changed.json()["IntegrationUri"] == "https://8.8.8.8/other"
    assert changed.json()["IntegrationMethod"] == "GET"
    listed = await call(aws, "GET", f"/v2/apis/{api}/integrations")
    assert len(listed.json()["Items"]) == 1
    assert (await call(aws, "DELETE", f"/v2/apis/{api}/integrations/{item}")).status_code == 204
    assert (
        error_of(await call(aws, "GET", f"/v2/apis/{api}/integrations/{item}"))
        == "NotFoundException"
    )


@pytest.mark.parametrize(
    ("body", "expected"),
    [
        (
            {"IntegrationType": "AWS_PROXY", "IntegrationUri": "arn:aws:lambda:x"},
            "UnsupportedOperation",
        ),
        ({"IntegrationType": "MOCK", "IntegrationUri": ADDRESS}, "UnsupportedOperation"),
        ({"IntegrationType": "FOO", "IntegrationUri": ADDRESS}, "BadRequestException"),
        (
            {
                "IntegrationType": "HTTP_PROXY",
                "IntegrationUri": ADDRESS,
                "ConnectionType": "VPC_LINK",
            },
            "UnsupportedOperation",
        ),
        (
            {"IntegrationType": "HTTP_PROXY", "IntegrationUri": ADDRESS, "TimeoutInMillis": 1000},
            "UnsupportedOperation",
        ),
        (
            {
                "IntegrationType": "HTTP_PROXY",
                "IntegrationUri": ADDRESS,
                "PayloadFormatVersion": "3.0",
            },
            "BadRequestException",
        ),
        (
            {"IntegrationType": "HTTP_PROXY", "IntegrationUri": "https://10.0.0.5/x"},
            "BadRequestException",
        ),
        (
            {"IntegrationType": "HTTP_PROXY", "IntegrationUri": "https://8.8.8.8/{id}"},
            "UnsupportedOperation",
        ),
        (
            {
                "IntegrationType": "HTTP_PROXY",
                "IntegrationUri": ADDRESS,
                "IntegrationMethod": "FOO",
            },
            "BadRequestException",
        ),
        (
            {
                "IntegrationType": "HTTP_PROXY",
                "IntegrationUri": ADDRESS,
                "RequestTemplates": {"a": "b"},
            },
            "UnsupportedOperation",
        ),
        ({"IntegrationType": "HTTP_PROXY"}, "ValidationError"),
    ],
)
async def test_an_integration_of_another_kind_is_refused(
    aws: Aws,
    on: None,
    body: dict[str, object],
    expected: str,
) -> None:
    api = await make_api(aws)
    assert error_of(await call(aws, "POST", f"/v2/apis/{api}/integrations", body)) == expected


async def test_an_integration_in_use_by_a_route_is_kept(aws: Aws, on: None) -> None:
    api = await make_api(aws)
    item = await make_integration(aws, api)
    await make_route(aws, api, "GET /pets", target=item)
    assert (
        error_of(await call(aws, "DELETE", f"/v2/apis/{api}/integrations/{item}"))
        == "ConflictException"
    )
    assert (
        error_of(
            await call(
                aws, "PATCH", f"/v2/apis/{api}/integrations/{item}", {"IntegrationMethod": "FOO"}
            )
        )
        == "BadRequestException"
    )
    assert (
        error_of(
            await call(
                aws,
                "PATCH",
                f"/v2/apis/{api}/integrations/{item}",
                {"RequestParameters": {"a": "b"}},
            )
        )
        == "UnsupportedOperation"
    )
    assert (
        error_of(await call(aws, "GET", f"/v2/apis/{api}/integrations/nothere1"))
        == "NotFoundException"
    )


async def test_a_route_is_made_read_changed_and_deleted(aws: Aws, on: None) -> None:
    api = await make_api(aws)
    item = await make_integration(aws, api)
    made = await call(
        aws,
        "POST",
        f"/v2/apis/{api}/routes",
        {
            "RouteKey": "GET /pets/{id}",
            "Target": f"integrations/{item}",
            "OperationName": "getPet",
        },
    )
    assert made.status_code == 201
    route = made.json()["RouteId"]
    assert made.json()["Target"] == f"integrations/{item}"
    assert made.json()["OperationName"] == "getPet"
    got = await call(aws, "GET", f"/v2/apis/{api}/routes/{route}")
    assert got.json()["RouteKey"] == "GET /pets/{id}"
    assert len((await call(aws, "GET", f"/v2/apis/{api}/routes")).json()["Items"]) == 1
    changed = await call(
        aws,
        "PATCH",
        f"/v2/apis/{api}/routes/{route}",
        {"RouteKey": "POST /pets", "OperationName": None},
    )
    assert changed.json()["RouteKey"] == "POST /pets"
    assert changed.json()["OperationName"] is None
    assert (await call(aws, "DELETE", f"/v2/apis/{api}/routes/{route}")).status_code == 204
    assert error_of(await call(aws, "GET", f"/v2/apis/{api}/routes/{route}")) == "NotFoundException"


async def test_a_route_that_is_refused_or_clashes_says_why(aws: Aws, on: None) -> None:
    api = await make_api(aws)
    item = await make_integration(aws, api)
    routes = f"/v2/apis/{api}/routes"
    await make_route(aws, api, "GET /pets", target=item)
    assert (
        error_of(await call(aws, "POST", routes, {"RouteKey": "GET /pets"})) == "ConflictException"
    )
    assert error_of(await call(aws, "POST", routes, {"RouteKey": "pets"})) == "BadRequestException"
    assert error_of(await call(aws, "POST", routes, {})) == "ValidationError"
    assert (
        error_of(
            await call(
                aws,
                "POST",
                routes,
                {
                    "RouteKey": "GET /x",
                    "Target": "integrations/nothere1",
                },
            )
        )
        == "NotFoundException"
    )
    assert (
        error_of(
            await call(
                aws,
                "POST",
                routes,
                {
                    "RouteKey": "GET /x",
                    "Target": "routes/x",
                },
            )
        )
        == "BadRequestException"
    )
    assert (
        error_of(
            await call(
                aws,
                "POST",
                routes,
                {
                    "RouteKey": "GET /x",
                    "AuthorizationType": "AWS_IAM",
                },
            )
        )
        == "UnsupportedOperation"
    )
    assert (
        error_of(
            await call(
                aws,
                "POST",
                routes,
                {
                    "RouteKey": "GET /x",
                    "ApiKeyRequired": True,
                },
            )
        )
        == "UnsupportedOperation"
    )
    assert (
        error_of(
            await call(
                aws,
                "POST",
                routes,
                {
                    "RouteKey": "GET /x",
                    "OperationName": "a\u0000",
                },
            )
        )
        == "ValidationError"
    )
    second = await make_route(aws, api, "POST /pets")
    assert (
        error_of(await call(aws, "PATCH", f"{routes}/{second}", {"RouteKey": "GET /pets"}))
        == "ConflictException"
    )
    assert (
        error_of(await call(aws, "PATCH", f"{routes}/{second}", {"RouteKey": "bad"}))
        == "BadRequestException"
    )
    assert error_of(await call(aws, "GET", f"{routes}/nothere1")) == "NotFoundException"
    assert error_of(await call(aws, "DELETE", f"{routes}/nothere1")) == "NotFoundException"


async def test_a_stage_with_auto_deploy_serves_the_routes_as_they_are(aws: Aws, on: None) -> None:
    api = await make_api(aws)
    item = await make_integration(aws, api)
    await make_route(aws, api, "GET /pets", target=item)
    made = await call(
        aws,
        "POST",
        f"/v2/apis/{api}/stages",
        {
            "StageName": "dev",
            "AutoDeploy": True,
            "Description": "dev",
            "Tags": {"env": "dev"},
        },
    )
    assert made.status_code == 201
    assert made.json()["AutoDeploy"] is True
    assert made.json()["DeploymentId"]
    assert (await call(aws, "GET", f"/v2/apis/{api}/stages/dev")).json()["StageName"] == "dev"
    assert len((await call(aws, "GET", f"/v2/apis/{api}/stages")).json()["Items"]) == 1
    deployments = (await call(aws, "GET", f"/v2/apis/{api}/deployments")).json()["Items"]
    assert deployments[0]["AutoDeployed"] is True
    described = await call(aws, "PATCH", f"/v2/apis/{api}/stages/dev", {"Description": "changed"})
    assert described.json()["Description"] == "changed"
    assert (
        error_of(
            await call(
                aws,
                "PATCH",
                f"/v2/apis/{api}/stages/dev",
                {"DeploymentId": made.json()["DeploymentId"]},
            )
        )
        == "BadRequestException"
    )
    switched = await call(aws, "PATCH", f"/v2/apis/{api}/stages/dev", {"AutoDeploy": False})
    assert switched.json()["AutoDeploy"] is False
    assert (await call(aws, "DELETE", f"/v2/apis/{api}/stages/dev")).status_code == 204
    assert error_of(await call(aws, "GET", f"/v2/apis/{api}/stages/dev")) == "NotFoundException"


async def test_a_stage_on_a_deployment_and_its_refusals(aws: Aws, on: None) -> None:
    api = await make_api(aws)
    item = await make_integration(aws, api)
    await make_route(aws, api, "GET /pets", target=item)
    dep = (await call(aws, "POST", f"/v2/apis/{api}/deployments", {"Description": "first"})).json()
    assert dep["AutoDeployed"] is False
    assert dep["DeploymentStatus"] == "DEPLOYED"
    assert dep["Description"] == "first"
    made = await call(
        aws,
        "POST",
        f"/v2/apis/{api}/stages",
        {"StageName": "prod", "DeploymentId": dep["DeploymentId"]},
    )
    assert made.status_code == 201
    assert made.json()["DeploymentId"] == dep["DeploymentId"]
    stages = f"/v2/apis/{api}/stages"
    assert error_of(await call(aws, "POST", stages, {"StageName": "prod"})) == "ConflictException"
    assert (
        error_of(await call(aws, "POST", stages, {"StageName": "x", "DeploymentId": "nothere1"}))
        == "NotFoundException"
    )
    assert (
        error_of(await call(aws, "POST", stages, {"StageName": "bad name"}))
        == "BadRequestException"
    )
    assert (
        error_of(await call(aws, "POST", stages, {"StageName": "x", "StageVariables": {"a": "b"}}))
        == "UnsupportedOperation"
    )
    assert (
        error_of(
            await call(
                aws,
                "POST",
                stages,
                {"StageName": "x", "AccessLogSettings": {"DestinationArn": "y"}},
            )
        )
        == "UnsupportedOperation"
    )
    assert (
        error_of(await call(aws, "POST", stages, {"StageName": "x", "Tags": {"a\u0000": "b"}}))
        == "ValidationError"
    )
    assert (
        error_of(await call(aws, "POST", stages, {"Description": "no name"})) == "ValidationError"
    )
    assert error_of(await call(aws, "GET", f"{stages}/nothere")) == "NotFoundException"
    assert (
        error_of(
            await call(
                aws,
                "PATCH",
                f"{stages}/prod",
                {
                    "RouteSettings": {"GET /pets": {"ThrottlingBurstLimit": 1}},
                },
            )
        )
        == "UnsupportedOperation"
    )
    assert (
        error_of(await call(aws, "PATCH", f"{stages}/prod", {"DeploymentId": "nothere1"}))
        == "NotFoundException"
    )


async def test_an_auto_deploy_stage_takes_no_deployment_of_its_own(aws: Aws, on: None) -> None:
    api = await make_api(aws)
    item = await make_integration(aws, api)
    await make_route(aws, api, "GET /pets", target=item)
    dep = (await call(aws, "POST", f"/v2/apis/{api}/deployments", {})).json()["DeploymentId"]
    await call(aws, "POST", f"/v2/apis/{api}/stages", {"StageName": "auto", "AutoDeploy": True})
    assert (
        error_of(await call(aws, "PATCH", f"/v2/apis/{api}/stages/auto", {"DeploymentId": dep}))
        == "BadRequestException"
    )


async def test_a_deployment_needs_routes_and_is_kept_while_a_stage_uses_it(
    aws: Aws, on: None
) -> None:
    api = await make_api(aws)
    assert (
        error_of(await call(aws, "POST", f"/v2/apis/{api}/deployments", {}))
        == "BadRequestException"
    )
    item = await make_integration(aws, api)
    await make_route(aws, api, "GET /pets", target=item)
    dep = (await call(aws, "POST", f"/v2/apis/{api}/deployments", {})).json()["DeploymentId"]
    assert len((await call(aws, "GET", f"/v2/apis/{api}/deployments")).json()["Items"]) == 1
    assert (await call(aws, "GET", f"/v2/apis/{api}/deployments/{dep}")).status_code == 200
    await call(aws, "POST", f"/v2/apis/{api}/stages", {"StageName": "prod", "DeploymentId": dep})
    assert (
        error_of(await call(aws, "DELETE", f"/v2/apis/{api}/deployments/{dep}"))
        == "ConflictException"
    )
    assert (await call(aws, "DELETE", f"/v2/apis/{api}/stages/prod")).status_code == 204
    assert (await call(aws, "DELETE", f"/v2/apis/{api}/deployments/{dep}")).status_code == 204
    assert (
        error_of(await call(aws, "GET", f"/v2/apis/{api}/deployments/{dep}")) == "NotFoundException"
    )
    assert (
        error_of(await call(aws, "DELETE", f"/v2/apis/{api}/deployments/{dep}"))
        == "NotFoundException"
    )


async def test_api_tags_are_put_read_and_removed(aws: Aws, on: None) -> None:
    api = await make_api(aws)
    path = f"/v2/tags/{quote(f'arn:aws:apigateway:us-east-1::/apis/{api}', safe='')}"
    assert (await call(aws, "POST", path, {"Tags": {"env": "dev"}})).status_code == 201
    assert (await call(aws, "GET", path)).json() == {"Tags": {"env": "dev"}}
    assert (await call(aws, "DELETE", path + "?tagKeys=env")).status_code == 204
    assert (await call(aws, "GET", path)).json() == {"Tags": {}}
    rest = f"/v2/tags/{quote('arn:aws:apigateway:us-east-1::/restapis/abc', safe='')}"
    assert error_of(await call(aws, "GET", rest)) == "UnsupportedOperation"
    missing = f"/v2/tags/{quote('arn:aws:apigateway:us-east-1::/apis/nothere1', safe='')}"
    assert error_of(await call(aws, "GET", missing)) == "NotFoundException"


@pytest.mark.parametrize("name", sorted(amazon.V2_REFUSED))
async def test_every_refused_http_api_part_says_why(aws: Aws, on: None, name: str) -> None:
    api = await make_api(aws)
    assert error_of(await call(aws, "GET", f"/v2/apis/{api}/{name}")) == "UnsupportedOperation"


@pytest.mark.parametrize("name", sorted(amazon.V2_DEEP_REFUSED))
async def test_every_refused_route_part_says_why(aws: Aws, on: None, name: str) -> None:
    api = await make_api(aws)
    item = await make_integration(aws, api)
    route = await make_route(aws, api, "GET /pets", target=item)
    refused = await call(aws, "GET", f"/v2/apis/{api}/routes/{route}/{name}")
    assert error_of(refused) == "UnsupportedOperation"


async def test_an_unknown_http_api_part_is_not_found(aws: Aws, on: None) -> None:
    api = await make_api(aws)
    assert error_of(await call(aws, "GET", f"/v2/apis/{api}/nothing")) == "NotFoundException"
