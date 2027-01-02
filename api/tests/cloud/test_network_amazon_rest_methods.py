"""API Gateway REST methods on our proxy, every operation over HTTP to the database: methods,
their mock and HTTP integrations, method and integration responses, and the tags of REST APIs and
their stages, with the refusal of each part this server does not serve. The gateway is switched on
here; no address is called."""

import json
from collections.abc import AsyncIterator, Iterator
from urllib.parse import quote

import httpx
import pytest
from fastapi import FastAPI

from app.cloud.network import proxy, settings_amazon
from app.cloud.network.settings_amazon import NetworkSettings

from .conftest import Aws
from .network_support import open_aws

JSON = {"content-type": "application/json"}
MOCK = {"type": "MOCK", "requestTemplates": {"application/json": '{"statusCode": 201}'}}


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


def patch(*operations: dict[str, object]) -> dict[str, object]:
    return {"patchOperations": list(operations)}


async def make_api(aws: Aws) -> tuple[str, str]:
    made = await call(aws, "POST", "/restapis", {"name": "shop"})
    assert made.status_code == 201
    return made.json()["id"], made.json()["rootResourceId"]


async def make_resource(aws: Aws, api: str, parent: str, part: str) -> str:
    made = await call(aws, "POST", f"/restapis/{api}/resources/{parent}", {"pathPart": part})
    assert made.status_code == 201
    return made.json()["id"]


async def make_get(aws: Aws, api: str, resource: str) -> str:
    """A GET method on a resource, with no integration yet. Returns the method's path."""
    method = f"/restapis/{api}/resources/{resource}/methods/GET"
    assert (await call(aws, "PUT", method, {"authorizationType": "NONE"})).status_code == 201
    return method


async def test_a_method_is_put_read_patched_and_deleted(aws: Aws, on: None) -> None:
    api, root = await make_api(aws)
    pets = await make_resource(aws, api, root, "pets")
    method = f"/restapis/{api}/resources/{pets}/methods/GET"
    made = await call(
        aws, "PUT", method, {"authorizationType": "NONE", "operationName": "listPets"}
    )
    assert made.status_code == 201
    assert made.json()["operationName"] == "listPets"
    again = await call(aws, "PUT", method, {})
    assert again.status_code == 200
    assert again.json()["operationName"] == "listPets"
    assert (await call(aws, "GET", method)).json()["httpMethod"] == "GET"
    renamed = await call(
        aws, "PATCH", method, patch({"op": "replace", "path": "/operationName", "value": "getPets"})
    )
    assert renamed.json()["operationName"] == "getPets"
    assert (await call(aws, "DELETE", method)).status_code == 204
    assert (await call(aws, "GET", method)).status_code == 404


async def test_a_method_of_another_kind_or_with_a_bad_part_is_refused(aws: Aws, on: None) -> None:
    api, root = await make_api(aws)
    pets = await make_resource(aws, api, root, "pets")
    method = await make_get(aws, api, pets)
    assert (
        error_of(
            await call(
                aws,
                "PUT",
                f"/restapis/{api}/resources/{pets}/methods/FOO",
                {"authorizationType": "NONE"},
            )
        )
        == "BadRequestException"
    )
    assert (
        error_of(await call(aws, "PUT", method, {"authorizationType": "AWS_IAM"}))
        == "UnsupportedOperation"
    )
    assert (
        error_of(await call(aws, "PUT", method, {"apiKeyRequired": True})) == "UnsupportedOperation"
    )
    assert (
        error_of(await call(aws, "PUT", method, {"operationName": "a\u0000"})) == "ValidationError"
    )
    assert (
        error_of(await call(aws, "PUT", f"/restapis/{api}/resources/nothere1/methods/GET", {}))
        == "NotFoundException"
    )
    assert (
        error_of(
            await call(
                aws,
                "PATCH",
                method,
                patch({"op": "replace", "path": "/authorizationType", "value": "AWS_IAM"}),
            )
        )
        == "UnsupportedOperation"
    )
    assert (
        error_of(
            await call(
                aws,
                "PATCH",
                method,
                patch({"op": "replace", "path": "/apiKeyRequired", "value": "true"}),
            )
        )
        == "UnsupportedOperation"
    )
    assert (
        error_of(
            await call(
                aws,
                "PATCH",
                method,
                patch({"op": "replace", "path": "/requestModels/x", "value": "y"}),
            )
        )
        == "UnsupportedOperation"
    )
    assert (
        error_of(
            await call(aws, "PATCH", method, patch({"op": "replace", "path": "/foo", "value": "y"}))
        )
        == "BadRequestException"
    )
    assert (
        error_of(await call(aws, "DELETE", f"/restapis/{api}/resources/{pets}/methods/PUT"))
        == "NotFoundException"
    )


async def test_a_mock_integration_is_put_read_patched_and_deleted(aws: Aws, on: None) -> None:
    api, root = await make_api(aws)
    pets = await make_resource(aws, api, root, "pets")
    method = await make_get(aws, api, pets)
    made = await call(aws, "PUT", method + "/integration", MOCK)
    assert made.status_code == 201
    assert made.json()["type"] == "MOCK"
    assert (await call(aws, "PUT", method + "/integration", MOCK)).status_code == 200
    got = await call(aws, "GET", method + "/integration")
    assert got.json()["requestTemplates"]["application/json"] == '{"statusCode": 201}'
    added = await call(
        aws,
        "PATCH",
        method + "/integration",
        patch({"op": "replace", "path": "/requestTemplates/application~1xml", "value": "<a/>"}),
    )
    assert added.status_code == 200
    assert added.json()["requestTemplates"]["application/xml"] == "<a/>"
    removed = await call(
        aws,
        "PATCH",
        method + "/integration",
        patch({"op": "remove", "path": "/requestTemplates/application~1xml"}),
    )
    assert "application/xml" not in removed.json()["requestTemplates"]
    assert (await call(aws, "DELETE", method + "/integration")).status_code == 204
    assert (await call(aws, "GET", method + "/integration")).status_code == 404


@pytest.mark.parametrize(
    ("body", "expected"),
    [
        (
            {"type": "AWS_PROXY", "uri": "arn:aws:apigateway:us-east-1:lambda:path/x"},
            "UnsupportedOperation",
        ),
        ({"type": "FOO"}, "BadRequestException"),
        ({"type": "MOCK", "uri": "https://8.8.8.8/x"}, "BadRequestException"),
        ({"type": "HTTP", "httpMethod": "GET", "uri": "https://10.0.0.5/x"}, "BadRequestException"),
        (
            {"type": "HTTP", "httpMethod": "GET", "uri": "https://8.8.8.8/{id}"},
            "UnsupportedOperation",
        ),
        ({"type": "HTTP", "uri": "https://8.8.8.8/x"}, "BadRequestException"),
        (
            {
                "type": "HTTP",
                "httpMethod": "GET",
                "uri": "https://8.8.8.8/x",
                "connectionType": "VPC_LINK",
            },
            "UnsupportedOperation",
        ),
        (
            {
                "type": "HTTP",
                "httpMethod": "GET",
                "uri": "https://8.8.8.8/x",
                "timeoutInMillis": 1000,
            },
            "UnsupportedOperation",
        ),
        (
            {
                "type": "HTTP",
                "httpMethod": "GET",
                "uri": "https://8.8.8.8/x",
                "requestTemplates": {"application/json": "{}"},
            },
            "UnsupportedOperation",
        ),
        (
            {
                "type": "HTTP",
                "httpMethod": "GET",
                "uri": "https://8.8.8.8/x",
                "passthroughBehavior": "NEVER",
            },
            "UnsupportedOperation",
        ),
        (
            {"type": "MOCK", "requestTemplates": {"application/json": "$input.json('$')"}},
            "UnsupportedOperation",
        ),
    ],
)
async def test_an_integration_of_another_kind_is_refused(
    aws: Aws,
    on: None,
    body: dict[str, object],
    expected: str,
) -> None:
    api, root = await make_api(aws)
    pets = await make_resource(aws, api, root, "pets")
    method = await make_get(aws, api, pets)
    assert error_of(await call(aws, "PUT", method + "/integration", body)) == expected


async def test_an_http_integration_is_made_and_its_address_changed(aws: Aws, on: None) -> None:
    api, root = await make_api(aws)
    pets = await make_resource(aws, api, root, "pets")
    method = await make_get(aws, api, pets)
    made = await call(
        aws,
        "PUT",
        method + "/integration",
        {
            "type": "HTTP_PROXY",
            "httpMethod": "ANY",
            "uri": "https://8.8.8.8/pets",
        },
    )
    assert made.status_code == 201
    assert made.json()["uri"] == "https://8.8.8.8/pets"
    changed = await call(
        aws,
        "PATCH",
        method + "/integration",
        patch({"op": "replace", "path": "/uri", "value": "https://8.8.8.8/other"}),
    )
    assert changed.json()["uri"] == "https://8.8.8.8/other"
    assert (
        error_of(
            await call(
                aws,
                "PATCH",
                method + "/integration",
                patch({"op": "replace", "path": "/uri", "value": "https://10.0.0.5/x"}),
            )
        )
        == "BadRequestException"
    )
    assert (
        error_of(
            await call(
                aws,
                "PATCH",
                method + "/integration",
                patch(
                    {"op": "replace", "path": "/requestTemplates/application~1json", "value": "{}"}
                ),
            )
        )
        == "BadRequestException"
    )


async def test_integration_responses_need_a_method_response_first(aws: Aws, on: None) -> None:
    api, root = await make_api(aws)
    pets = await make_resource(aws, api, root, "pets")
    method = await make_get(aws, api, pets)
    assert (await call(aws, "PUT", method + "/integration", MOCK)).status_code == 201
    templates = {"responseTemplates": {"application/json": "{}"}}
    missing = await call(aws, "PUT", method + "/integration/responses/200", templates)
    assert error_of(missing) == "BadRequestException"
    response = await call(aws, "PUT", method + "/responses/200", {})
    assert response.status_code == 201
    assert response.json() == {"statusCode": "200"}
    made = await call(aws, "PUT", method + "/integration/responses/200", templates)
    assert made.status_code == 201
    assert made.json()["statusCode"] == "200"
    assert (
        await call(aws, "PUT", method + "/integration/responses/200", templates)
    ).status_code == 200
    got = await call(aws, "GET", method + "/integration/responses/200")
    assert got.json()["responseTemplates"] == {"application/json": "{}"}
    assert (await call(aws, "GET", method + "/responses/200")).json()["statusCode"] == "200"
    assert (await call(aws, "DELETE", method + "/integration/responses/200")).status_code == 204
    assert (await call(aws, "GET", method + "/integration/responses/200")).status_code == 404
    assert (await call(aws, "DELETE", method + "/responses/200")).status_code == 204
    assert (await call(aws, "DELETE", method + "/responses/200")).status_code == 404
    assert (await call(aws, "GET", method + "/responses/200")).status_code == 404


async def test_responses_refuse_a_bad_code_and_the_parts_not_served(aws: Aws, on: None) -> None:
    api, root = await make_api(aws)
    pets = await make_resource(aws, api, root, "pets")
    method = await make_get(aws, api, pets)
    assert error_of(await call(aws, "PUT", method + "/responses/99", {})) == "BadRequestException"
    assert error_of(await call(aws, "GET", method + "/responses/200")) == "NotFoundException"
    assert (
        error_of(
            await call(
                aws,
                "PUT",
                method + "/responses/200",
                {
                    "responseModels": {"application/json": "Empty"},
                },
            )
        )
        == "UnsupportedOperation"
    )
    assert (await call(aws, "PUT", method + "/responses/200", {})).status_code == 201
    assert (await call(aws, "PUT", method + "/integration", MOCK)).status_code == 201
    assert (
        error_of(
            await call(
                aws,
                "PUT",
                method + "/integration/responses/200",
                {
                    "selectionPattern": "x",
                },
            )
        )
        == "UnsupportedOperation"
    )
    assert (
        error_of(
            await call(
                aws,
                "PUT",
                method + "/integration/responses/200",
                {
                    "responseTemplates": {"application/json": "$input.body"},
                },
            )
        )
        == "UnsupportedOperation"
    )
    assert (
        error_of(await call(aws, "GET", method + "/integration/responses/200"))
        == "NotFoundException"
    )


async def test_an_http_integration_has_no_integration_responses(aws: Aws, on: None) -> None:
    api, root = await make_api(aws)
    pets = await make_resource(aws, api, root, "pets")
    method = await make_get(aws, api, pets)
    await call(aws, "PUT", method + "/responses/200", {})
    await call(
        aws,
        "PUT",
        method + "/integration",
        {
            "type": "HTTP",
            "httpMethod": "GET",
            "uri": "https://8.8.8.8/pets",
        },
    )
    refused = await call(aws, "PUT", method + "/integration/responses/200", {})
    assert error_of(refused) == "UnsupportedOperation"


async def test_rest_api_tags_are_put_read_and_removed(aws: Aws, on: None) -> None:
    api, _ = await make_api(aws)
    path = f"/tags/{quote(f'arn:aws:apigateway:us-east-1::/restapis/{api}', safe='')}"
    assert (await call(aws, "PUT", path, {"tags": {"env": "dev"}})).status_code == 201
    assert (await call(aws, "GET", path)).json() == {"tags": {"env": "dev"}}
    assert (await call(aws, "DELETE", path + "?tagKeys=env")).status_code == 204
    assert (await call(aws, "GET", path)).json() == {"tags": {}}
    too_many = {f"k{number}": "v" for number in range(51)}
    assert error_of(await call(aws, "PUT", path, {"tags": too_many})) == "BadRequestException"


async def test_stage_tags_and_refused_tag_arns(aws: Aws, on: None) -> None:
    api, root = await make_api(aws)
    pets = await make_resource(aws, api, root, "pets")
    await make_get(aws, api, pets)
    await call(aws, "POST", f"/restapis/{api}/deployments", {"stageName": "dev"})
    stage = f"/tags/{quote(f'arn:aws:apigateway:us-east-1::/restapis/{api}/stages/dev', safe='')}"
    assert (await call(aws, "PUT", stage, {"tags": {"tier": "gold"}})).status_code == 201
    assert (await call(aws, "GET", stage)).json() == {"tags": {"tier": "gold"}}
    nostage = (
        f"/tags/{quote(f'arn:aws:apigateway:us-east-1::/restapis/{api}/stages/nope', safe='')}"
    )
    assert error_of(await call(aws, "GET", nostage)) == "NotFoundException"
    other = f"/tags/{quote('arn:aws:apigateway:us-east-1::/apis/abc', safe='')}"
    assert error_of(await call(aws, "GET", other)) == "UnsupportedOperation"
