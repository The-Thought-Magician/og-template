"""API Gateway REST APIs on our proxy, every operation over HTTP to the database: the APIs and their
paging, resources and their paths, deployments and stages, and every refusal of the service. The
gateway is switched on here; no address is called. Errors carry the cloud's error name in the
`x-amzn-errortype` header, which is what the official client reads."""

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


async def make_api(aws: Aws, name: str = "shop") -> tuple[str, str]:
    made = await call(aws, "POST", "/restapis", {"name": name})
    assert made.status_code == 201
    return made.json()["id"], made.json()["rootResourceId"]


async def make_resource(aws: Aws, api: str, parent: str, part: str) -> str:
    made = await call(aws, "POST", f"/restapis/{api}/resources/{parent}", {"pathPart": part})
    assert made.status_code == 201
    return made.json()["id"]


async def make_mock_get(aws: Aws, api: str, resource: str) -> None:
    method = f"/restapis/{api}/resources/{resource}/methods/GET"
    assert (await call(aws, "PUT", method, {"authorizationType": "NONE"})).status_code == 201
    mock = {"type": "MOCK", "requestTemplates": {"application/json": '{"statusCode": 200}'}}
    assert (await call(aws, "PUT", method + "/integration", mock)).status_code == 201


def patch(*operations: dict[str, object]) -> dict[str, object]:
    return {"patchOperations": list(operations)}


async def test_an_api_is_made_read_renamed_and_deleted(aws: Aws, on: None) -> None:
    api, root = await make_api(aws, "shop")
    assert root
    found = await call(aws, "GET", f"/restapis/{api}")
    assert found.status_code == 200
    assert found.json()["name"] == "shop"
    renamed = await call(
        aws,
        "PATCH",
        f"/restapis/{api}",
        patch(
            {"op": "replace", "path": "/name", "value": "shop2"},
            {"op": "replace", "path": "/description", "value": "the shop"},
            {"op": "replace", "path": "/disableExecuteApiEndpoint", "value": "true"},
        ),
    )
    assert renamed.status_code == 200
    body = renamed.json()
    assert body["name"] == "shop2"
    assert body["description"] == "the shop"
    assert body["disableExecuteApiEndpoint"] is True
    assert (await call(aws, "DELETE", f"/restapis/{api}")).status_code == 202
    assert (await call(aws, "GET", f"/restapis/{api}")).status_code == 404


async def test_apis_are_listed_in_pages_with_a_position_token(aws: Aws, on: None) -> None:
    for name in ("a-shop", "b-shop", "c-shop"):
        await make_api(aws, name)
    first = await call(aws, "GET", "/restapis?limit=2")
    assert first.status_code == 200
    assert len(first.json()["item"]) == 2
    token = quote(first.json()["position"], safe="")
    rest = await call(aws, "GET", f"/restapis?limit=2&position={token}")
    assert rest.status_code == 200
    assert len(rest.json()["item"]) == 1
    assert "position" not in rest.json()


async def test_a_bad_list_limit_or_position_is_refused(aws: Aws, on: None) -> None:
    await make_api(aws)
    limit = await call(aws, "GET", "/restapis?limit=0")
    assert (limit.status_code, error_of(limit)) == (400, "BadRequestException")
    position = await call(aws, "GET", "/restapis?position=not-a-token")
    assert (position.status_code, error_of(position)) == (400, "InvalidNextTokenException")


async def test_a_missing_api_is_not_found(aws: Aws, on: None) -> None:
    missing = await call(aws, "GET", "/restapis/nothere1")
    assert (missing.status_code, error_of(missing)) == (404, "NotFoundException")


async def test_an_api_with_a_refused_name_or_field_is_refused(
    aws: Aws,
    limited: Aws,
    on: None,
) -> None:
    await make_api(aws, "shop")
    unnamed = await call(aws, "POST", "/restapis", {"name": "a\u0000b"})
    assert error_of(unnamed) == "ValidationError"
    refused = await call(aws, "POST", "/restapis", {"name": "shop", "policy": "{}"})
    assert (refused.status_code, error_of(refused)) == (400, "UnsupportedOperation")
    by_limited = await call(limited, "POST", "/restapis", {"name": "shop"})
    assert error_of(by_limited) == "UnsupportedOperation"


async def test_an_api_can_be_made_with_tags_and_execute_switched_off(aws: Aws, on: None) -> None:
    made = await call(
        aws,
        "POST",
        "/restapis",
        {
            "name": "tagged",
            "disableExecuteApiEndpoint": True,
            "tags": {"env": "dev"},
        },
    )
    assert made.status_code == 201
    assert made.json()["disableExecuteApiEndpoint"] is True
    assert made.json()["tags"] == {"env": "dev"}


async def test_a_bad_api_patch_is_refused(aws: Aws, on: None) -> None:
    api, _ = await make_api(aws)
    refused = await call(
        aws,
        "PATCH",
        f"/restapis/{api}",
        patch({"op": "replace", "path": "/endpointConfiguration/types", "value": "EDGE"}),
    )
    assert error_of(refused) == "UnsupportedOperation"
    copied = await call(
        aws,
        "PATCH",
        f"/restapis/{api}",
        patch({"op": "copy", "path": "/name", "from": "/description"}),
    )
    assert error_of(copied) == "UnsupportedOperation"
    unknown = await call(
        aws, "PATCH", f"/restapis/{api}", patch({"op": "replace", "path": "/foo", "value": "x"})
    )
    assert error_of(unknown) == "BadRequestException"
    not_a_list = await call(aws, "PATCH", f"/restapis/{api}", {"patchOperations": "name"})
    assert error_of(not_a_list) == "BadRequestException"


async def test_resources_are_made_under_their_parents_with_full_paths(aws: Aws, on: None) -> None:
    api, root = await make_api(aws)
    pets = await make_resource(aws, api, root, "pets")
    made = await call(aws, "POST", f"/restapis/{api}/resources/{pets}", {"pathPart": "{id}"})
    assert made.status_code == 201
    assert made.json()["path"] == "/pets/{id}"
    listed = await call(aws, "GET", f"/restapis/{api}/resources")
    assert sorted(item["path"] for item in listed.json()["item"]) == ["/", "/pets", "/pets/{id}"]
    one = await call(aws, "GET", f"/restapis/{api}/resources/{pets}")
    assert one.json()["path"] == "/pets"


async def test_a_resource_path_that_is_taken_or_bad_is_refused(aws: Aws, on: None) -> None:
    api, root = await make_api(aws)
    await make_resource(aws, api, root, "pets")
    taken = await call(aws, "POST", f"/restapis/{api}/resources/{root}", {"pathPart": "pets"})
    assert (taken.status_code, error_of(taken)) == (409, "ConflictException")
    await make_resource(aws, api, root, "{a}")
    second = await call(aws, "POST", f"/restapis/{api}/resources/{root}", {"pathPart": "{b}"})
    assert error_of(second) == "ConflictException"
    bad = await call(aws, "POST", f"/restapis/{api}/resources/{root}", {"pathPart": "bad part!"})
    assert error_of(bad) == "BadRequestException"
    no_parent = await call(aws, "POST", f"/restapis/{api}/resources/nothere1", {"pathPart": "x"})
    assert error_of(no_parent) == "NotFoundException"


async def test_a_resource_is_renamed_and_its_children_follow(aws: Aws, on: None) -> None:
    api, root = await make_api(aws)
    pets = await make_resource(aws, api, root, "pets")
    child = await make_resource(aws, api, pets, "{id}")
    renamed = await call(
        aws,
        "PATCH",
        f"/restapis/{api}/resources/{pets}",
        patch({"op": "replace", "path": "/pathPart", "value": "felines"}),
    )
    assert renamed.status_code == 200
    assert renamed.json()["path"] == "/felines"
    moved = await call(aws, "GET", f"/restapis/{api}/resources/{child}")
    assert moved.json()["path"] == "/felines/{id}"


async def test_a_resource_rename_to_a_taken_or_bad_path_is_refused(aws: Aws, on: None) -> None:
    api, root = await make_api(aws)
    pets = await make_resource(aws, api, root, "pets")
    await make_resource(aws, api, root, "dogs")
    taken = await call(
        aws,
        "PATCH",
        f"/restapis/{api}/resources/{pets}",
        patch({"op": "replace", "path": "/pathPart", "value": "dogs"}),
    )
    assert error_of(taken) == "ConflictException"
    bad = await call(
        aws,
        "PATCH",
        f"/restapis/{api}/resources/{pets}",
        patch({"op": "replace", "path": "/pathPart", "value": "bad part!"}),
    )
    assert error_of(bad) == "BadRequestException"
    same = await call(
        aws,
        "PATCH",
        f"/restapis/{api}/resources/{pets}",
        patch({"op": "replace", "path": "/pathPart", "value": "pets"}),
    )
    assert same.status_code == 200
    root_change = await call(
        aws,
        "PATCH",
        f"/restapis/{api}/resources/{root}",
        patch({"op": "replace", "path": "/pathPart", "value": "x"}),
    )
    assert error_of(root_change) == "BadRequestException"


async def test_resources_list_their_methods_when_asked(aws: Aws, on: None) -> None:
    api, root = await make_api(aws)
    pets = await make_resource(aws, api, root, "pets")
    await make_mock_get(aws, api, pets)
    embedded = await call(aws, "GET", f"/restapis/{api}/resources?embed=methods")
    methods = [item.get("resourceMethods", {}) for item in embedded.json()["item"]]
    assert any("GET" in found for found in methods)
    one = await call(aws, "GET", f"/restapis/{api}/resources/{pets}?embed=methods")
    assert "GET" in one.json()["resourceMethods"]


async def test_a_resource_and_its_children_are_deleted_together(aws: Aws, on: None) -> None:
    api, root = await make_api(aws)
    pets = await make_resource(aws, api, root, "pets")
    child = await make_resource(aws, api, pets, "{id}")
    assert (await call(aws, "DELETE", f"/restapis/{api}/resources/{pets}")).status_code == 202
    assert (await call(aws, "GET", f"/restapis/{api}/resources/{child}")).status_code == 404
    assert (
        error_of(await call(aws, "DELETE", f"/restapis/{api}/resources/{root}"))
        == "BadRequestException"
    )
    assert (
        error_of(
            await call(
                aws,
                "PATCH",
                f"/restapis/{api}/resources/{root}",
                patch({"op": "replace", "path": "/pathPart", "value": "x"}),
            )
        )
        == "BadRequestException"
    )


async def test_the_account_and_an_unknown_route_answer(aws: Aws, on: None) -> None:
    account = await call(aws, "GET", "/account")
    assert account.status_code == 200
    assert account.json()["apiKeyVersion"] == "1"
    unknown = await call(aws, "GET", "/restapis/nothere1/nothing")
    assert (unknown.status_code, error_of(unknown)) == (404, "NotFoundException")


async def test_deployments_and_stages_serve_the_copy_they_were_made_from(
    aws: Aws, on: None
) -> None:
    api, root = await make_api(aws)
    pets = await make_resource(aws, api, root, "pets")
    await make_mock_get(aws, api, pets)
    made = await call(
        aws,
        "POST",
        f"/restapis/{api}/deployments",
        {
            "stageName": "dev",
            "description": "first",
            "variables": {"region": "north"},
        },
    )
    assert made.status_code == 201
    dep = made.json()["id"]
    stage = await call(aws, "GET", f"/restapis/{api}/stages/dev")
    assert stage.json()["deploymentId"] == dep
    assert stage.json()["variables"] == {"region": "north"}
    assert (await call(aws, "GET", f"/restapis/{api}/deployments")).json()["item"][0]["id"] == dep
    assert (await call(aws, "GET", f"/restapis/{api}/deployments/{dep}")).status_code == 200
    second = (await call(aws, "POST", f"/restapis/{api}/deployments", {})).json()["id"]
    described = await call(
        aws,
        "PATCH",
        f"/restapis/{api}/deployments/{second}",
        patch({"op": "replace", "path": "/description", "value": "second"}),
    )
    assert described.json()["description"] == "second"
    assert (
        error_of(
            await call(
                aws,
                "PATCH",
                f"/restapis/{api}/deployments/{second}",
                patch({"op": "replace", "path": "/id", "value": "x"}),
            )
        )
        == "BadRequestException"
    )
    prod = await call(
        aws, "POST", f"/restapis/{api}/stages", {"stageName": "prod", "deploymentId": dep}
    )
    assert prod.status_code == 201
    assert (await call(aws, "GET", f"/restapis/{api}/stages")).json()["item"][0][
        "stageName"
    ] == "dev"
    moved = await call(
        aws,
        "PATCH",
        f"/restapis/{api}/stages/prod",
        patch(
            {"op": "replace", "path": "/deploymentId", "value": second},
            {"op": "replace", "path": "/description", "value": "live"},
            {"op": "add", "path": "/variables/tier", "value": "gold"},
        ),
    )
    assert moved.status_code == 200
    assert moved.json()["deploymentId"] == second
    assert moved.json()["variables"]["tier"] == "gold"
    removed = await call(
        aws,
        "PATCH",
        f"/restapis/{api}/stages/prod",
        patch({"op": "remove", "path": "/variables/tier"}),
    )
    assert "tier" not in removed.json()["variables"]


async def test_a_deployment_or_stage_that_is_refused_says_why(aws: Aws, on: None) -> None:
    api, root = await make_api(aws)
    empty = await call(aws, "POST", f"/restapis/{api}/deployments", {"description": "x"})
    assert error_of(empty) == "BadRequestException"
    pets = await make_resource(aws, api, root, "pets")
    await make_mock_get(aws, api, pets)
    dep = (await call(aws, "POST", f"/restapis/{api}/deployments", {"stageName": "dev"})).json()[
        "id"
    ]
    assert (
        error_of(
            await call(
                aws, "POST", f"/restapis/{api}/stages", {"stageName": "dev", "deploymentId": dep}
            )
        )
        == "ConflictException"
    )
    assert (
        error_of(
            await call(
                aws,
                "POST",
                f"/restapis/{api}/stages",
                {"stageName": "x", "deploymentId": "nothere1"},
            )
        )
        == "NotFoundException"
    )
    assert (
        error_of(
            await call(
                aws,
                "POST",
                f"/restapis/{api}/stages",
                {"stageName": "x", "deploymentId": dep, "cacheClusterEnabled": True},
            )
        )
        == "UnsupportedOperation"
    )
    assert (
        error_of(
            await call(
                aws,
                "POST",
                f"/restapis/{api}/stages",
                {"stageName": "bad name", "deploymentId": dep},
            )
        )
        == "BadRequestException"
    )
    assert (
        error_of(
            await call(
                aws,
                "POST",
                f"/restapis/{api}/stages",
                {"stageName": "beta", "deploymentId": dep, "variables": {"a\u0000": "x"}},
            )
        )
        == "ValidationError"
    )
    assert (
        error_of(
            await call(
                aws,
                "POST",
                f"/restapis/{api}/deployments",
                {"stageName": "gamma", "description": "a\u0000"},
            )
        )
        == "ValidationError"
    )
    assert (
        error_of(
            await call(
                aws,
                "PATCH",
                f"/restapis/{api}/stages/dev",
                patch({"op": "replace", "path": "/cacheClusterEnabled", "value": "true"}),
            )
        )
        == "UnsupportedOperation"
    )
    assert (
        error_of(
            await call(
                aws,
                "PATCH",
                f"/restapis/{api}/stages/dev",
                patch({"op": "replace", "path": "/foo", "value": "x"}),
            )
        )
        == "BadRequestException"
    )
    assert (
        error_of(await call(aws, "GET", f"/restapis/{api}/stages/nothere")) == "NotFoundException"
    )
    assert (
        error_of(await call(aws, "GET", f"/restapis/{api}/deployments/nothere1"))
        == "NotFoundException"
    )


async def test_a_deployment_used_by_a_stage_is_kept_until_the_stage_goes(
    aws: Aws, on: None
) -> None:
    api, root = await make_api(aws)
    pets = await make_resource(aws, api, root, "pets")
    await make_mock_get(aws, api, pets)
    dep = (await call(aws, "POST", f"/restapis/{api}/deployments", {"stageName": "dev"})).json()[
        "id"
    ]
    assert (
        error_of(await call(aws, "DELETE", f"/restapis/{api}/deployments/{dep}"))
        == "ConflictException"
    )
    assert (await call(aws, "DELETE", f"/restapis/{api}/stages/dev")).status_code == 202
    assert (await call(aws, "DELETE", f"/restapis/{api}/stages/dev")).status_code == 404
    assert (await call(aws, "DELETE", f"/restapis/{api}/deployments/{dep}")).status_code == 202
    assert (await call(aws, "GET", f"/restapis/{api}/deployments/{dep}")).status_code == 404


@pytest.mark.parametrize("name", sorted(amazon.TOP_REFUSED))
async def test_every_refused_top_level_part_says_why(aws: Aws, on: None, name: str) -> None:
    refused = await call(aws, "GET", f"/{name}")
    assert (refused.status_code, error_of(refused)) == (400, "UnsupportedOperation")


@pytest.mark.parametrize("name", sorted(amazon.REST_REFUSED))
async def test_every_refused_rest_part_says_why(aws: Aws, on: None, name: str) -> None:
    api, _ = await make_api(aws)
    refused = await call(aws, "GET", f"/restapis/{api}/{name}")
    assert error_of(refused) == "UnsupportedOperation"


@pytest.mark.parametrize("name", sorted(amazon.STAGE_REFUSED))
async def test_every_refused_stage_part_says_why(aws: Aws, on: None, name: str) -> None:
    api, _ = await make_api(aws)
    refused = await call(aws, "GET", f"/restapis/{api}/stages/dev/{name}")
    assert error_of(refused) == "UnsupportedOperation"


async def test_an_import_of_a_definition_is_refused(aws: Aws, on: None) -> None:
    refused = await call(aws, "POST", "/restapis?mode=import", {"name": "x"})
    assert error_of(refused) == "UnsupportedOperation"
