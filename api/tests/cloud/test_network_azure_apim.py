"""Azure API Management services, their APIs and their operations: the calls, the refusals, the
routes the proxy is given, and the calls this server does not run. No Azure account is called."""

from collections.abc import Mapping

import httpx
import pytest
from fastapi import FastAPI

from app.cloud.network import azure_routes, proxy
from app.cloud.network.settings_amazon import network_settings

from .network_azure_support import (  # noqa: F401 (the fixtures are used by name)
    APIM,
    BASE,
    call,
    creds,
    error_code,
    headers,
    http,
    reset_settings,
    switch,
)

PATH = f"{BASE}/Microsoft.ApiManagement/service"
SERVICE = {
    "location": "local",
    "sku": {"name": "Developer", "capacity": 1},
    "properties": {"publisherEmail": "owner@example.com", "publisherName": "Owner"},
}
API = {
    "properties": {
        "path": "pets",
        "displayName": "Pets",
        "serviceUrl": "https://backend.example.com/pets",
        "protocols": ["http"],
    }
}
OPERATION = {"properties": {"displayName": "Get", "method": "get", "urlTemplate": "/{id}"}}


@pytest.fixture
def apim(monkeypatch: pytest.MonkeyPatch) -> None:
    switch(monkeypatch, "NETWORK_GATEWAYS_ENABLED")


async def _service(http: httpx.AsyncClient, headers: dict[str, str], name: str = "shop") -> None:
    made = await call(http, "PUT", f"{PATH}/{name}", headers, APIM, body=SERVICE)
    assert made.status_code == 201, made.text


async def _api(
    http: httpx.AsyncClient, headers: dict[str, str], body: object = API
) -> httpx.Response:
    return await call(http, "PUT", f"{PATH}/shop/apis/pets", headers, APIM, body=body)


async def test_a_service_is_made_read_changed_and_deleted(
    http: httpx.AsyncClient, headers: dict[str, str], apim: None
) -> None:
    await _service(http, headers)
    got = await call(http, "GET", f"{PATH}/shop", headers, APIM)
    body = got.json()
    assert body["properties"]["gatewayUrl"].endswith("/gateway/shop")
    assert body["properties"]["provisioningState"] == "Succeeded"
    assert body["sku"] == {"name": "Developer", "capacity": 1}
    patched = await call(
        http,
        "PATCH",
        f"{PATH}/shop",
        headers,
        APIM,
        body={"properties": {"publisherName": "Someone else"}},
    )
    assert patched.json()["properties"]["publisherName"] == "Someone else"
    listed = await call(http, "GET", f"{BASE}/Microsoft.ApiManagement/service", headers, APIM)
    assert [item["name"] for item in listed.json()["value"]] == ["shop"]
    gone = await call(http, "DELETE", f"{PATH}/shop", headers, APIM)
    assert gone.status_code == 200
    assert (await call(http, "GET", f"{PATH}/shop", headers, APIM)).status_code == 404


@pytest.mark.parametrize(
    ("change", "code"),
    [
        ({"sku": {"name": "Isolated", "capacity": 1}}, "NotSupported"),
        ({"sku": {"name": "Developer", "capacity": 2}}, "NotSupported"),
        ({"properties": {"publisherEmail": "bad", "publisherName": "x"}}, "InvalidRequestContent"),
        ({"properties": {"publisherName": "x"}}, "InvalidRequestContent"),
        (
            {"properties": {"publisherEmail": "a@b.co", "publisherName": "x", "zones": ["1"]}},
            "NotSupported",
        ),
        (
            {
                "properties": {
                    "publisherEmail": "a@b.co",
                    "publisherName": "x",
                    "additionalLocations": [{}],
                }
            },
            "NotSupported",
        ),
        ({"identity": {"type": "SystemAssigned"}}, "NotSupported"),
        ({"location": "westus"}, "LocationNotAvailableForResourceType"),
    ],
)
async def test_a_service_is_refused_when_it_asks_for_what_we_do_not_run(
    http: httpx.AsyncClient,
    headers: dict[str, str],
    apim: None,
    change: dict[str, object],
    code: str,
) -> None:
    body = SERVICE | change
    made = await call(http, "PUT", f"{PATH}/bad", headers, APIM, body=body)
    assert made.status_code == 400, made.text
    assert error_code(made) == code


async def test_a_service_name_and_a_limit_are_checked(
    http: httpx.AsyncClient, headers: dict[str, str], apim: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    bad_name = await call(http, "PUT", f"{PATH}/-bad", headers, APIM, body=SERVICE)
    assert error_code(bad_name) == "InvalidResourceName"
    monkeypatch.setenv("NETWORK_AZURE_SERVICE_LIMIT", "1")
    from app.cloud.network.settings_azure import azure_network_settings

    azure_network_settings.cache_clear()
    await _service(http, headers, "first")
    full = await call(http, "PUT", f"{PATH}/second", headers, APIM, body=SERVICE)
    assert error_code(full) == "QuotaExceeded"


async def test_an_api_and_its_operations_are_made_and_listed(
    http: httpx.AsyncClient, headers: dict[str, str], apim: None
) -> None:
    await _service(http, headers)
    made = await _api(http, headers)
    assert made.status_code == 201, made.text
    assert made.json()["properties"]["path"] == "pets"
    changed = await call(
        http,
        "PATCH",
        f"{PATH}/shop/apis/pets",
        headers,
        APIM,
        body={"properties": {"displayName": "Pets again"}},
    )
    assert changed.json()["properties"]["displayName"] == "Pets again"
    assert (await _api(http, headers)).status_code == 200
    apis = await call(http, "GET", f"{PATH}/shop/apis", headers, APIM)
    assert [item["name"] for item in apis.json()["value"]] == ["pets"]
    op = await call(
        http, "PUT", f"{PATH}/shop/apis/pets/operations/get", headers, APIM, body=OPERATION
    )
    assert op.status_code == 201, op.text
    assert op.json()["properties"]["method"] == "GET"
    listed = await call(http, "GET", f"{PATH}/shop/apis/pets/operations", headers, APIM)
    assert len(listed.json()["value"]) == 1
    one = await call(http, "GET", f"{PATH}/shop/apis/pets/operations/get", headers, APIM)
    assert one.json()["properties"]["urlTemplate"] == "/{id}"
    renamed = await call(
        http,
        "PATCH",
        f"{PATH}/shop/apis/pets/operations/get",
        headers,
        APIM,
        body={"properties": {"displayName": "Read"}},
    )
    assert renamed.json()["properties"]["displayName"] == "Read"
    removed = await call(http, "DELETE", f"{PATH}/shop/apis/pets/operations/get", headers, APIM)
    assert removed.status_code == 200
    assert (
        await call(http, "GET", f"{PATH}/shop/apis/pets/operations/get", headers, APIM)
    ).status_code == 404


@pytest.mark.parametrize(
    ("body", "code"),
    [
        ({"properties": {"displayName": "x"}}, "InvalidRequestContent"),
        (
            {
                "properties": {
                    "path": "p",
                    "serviceUrl": "https://b.example.com",
                    "protocols": ["https"],
                }
            },
            "NotSupported",
        ),
        (
            {
                "properties": {
                    "path": "p",
                    "serviceUrl": "https://b.example.com",
                    "subscriptionRequired": True,
                }
            },
            "NotSupported",
        ),
        (
            {"properties": {"path": "p", "serviceUrl": "http://b.example.com"}},
            "InvalidRequestContent",
        ),
        (
            {"properties": {"path": "p", "serviceUrl": "https://10.0.0.5/x"}},
            "InvalidRequestContent",
        ),
        (
            {
                "properties": {
                    "path": "p",
                    "serviceUrl": "https://b.example.com",
                    "format": "openapi+json",
                }
            },
            "NotSupported",
        ),
        (
            {"properties": {"path": "p", "serviceUrl": "https://b.example.com", "apiType": "soap"}},
            "NotSupported",
        ),
        (
            {"properties": {"path": "has space", "serviceUrl": "https://b.example.com"}},
            "InvalidRequestContent",
        ),
    ],
)
async def test_an_api_is_refused_when_it_asks_for_what_we_do_not_run(
    http: httpx.AsyncClient,
    headers: dict[str, str],
    apim: None,
    body: Mapping[str, object],
    code: str,
) -> None:
    await _service(http, headers)
    response = await _api(http, headers, body=body)
    assert response.status_code == 400, response.text
    assert error_code(response) == code


async def test_an_api_path_is_taken_once_in_a_service(
    http: httpx.AsyncClient, headers: dict[str, str], apim: None
) -> None:
    await _service(http, headers)
    await _api(http, headers)
    second = await call(http, "PUT", f"{PATH}/shop/apis/other", headers, APIM, body=API)
    assert second.status_code == 409
    assert error_code(second) == "Conflict"


async def test_an_operation_is_refused_with_a_policy_or_a_taken_template(
    http: httpx.AsyncClient, headers: dict[str, str], apim: None
) -> None:
    await _service(http, headers)
    await _api(http, headers)
    with_policy = OPERATION | {"properties": OPERATION["properties"] | {"policies": "<policies/>"}}
    refused = await call(
        http, "PUT", f"{PATH}/shop/apis/pets/operations/a", headers, APIM, body=with_policy
    )
    assert error_code(refused) == "NotSupported"
    await call(http, "PUT", f"{PATH}/shop/apis/pets/operations/get", headers, APIM, body=OPERATION)
    taken = await call(
        http, "PUT", f"{PATH}/shop/apis/pets/operations/again", headers, APIM, body=OPERATION
    )
    assert taken.status_code == 409


async def test_an_operation_has_a_method_and_a_template(
    http: httpx.AsyncClient, headers: dict[str, str], apim: None
) -> None:
    await _service(http, headers)
    await _api(http, headers)
    for props in (
        {"displayName": "x", "method": "CONNECT", "urlTemplate": "/a"},
        {"displayName": "x", "method": "GET", "urlTemplate": "no-slash"},
        {"displayName": "x", "method": "GET", "urlTemplate": "/{open"},
        {"displayName": "x", "urlTemplate": "/a"},
    ):
        response = await call(
            http,
            "PUT",
            f"{PATH}/shop/apis/pets/operations/x",
            headers,
            APIM,
            body={"properties": props},
        )
        assert error_code(response) == "InvalidRequestContent", props


async def test_the_calls_this_server_does_not_run_are_refused(
    http: httpx.AsyncClient, headers: dict[str, str], apim: None
) -> None:
    await _service(http, headers)
    backup = await call(http, "POST", f"{PATH}/shop/backup", headers, APIM, body={})
    assert backup.status_code == 400
    assert error_code(backup) == "NotSupported"
    policy = await call(http, "GET", f"{PATH}/shop/apis/pets/policies/x", headers, APIM)
    assert error_code(policy) == "NotSupported"


async def test_the_routes_the_proxy_gets_are_built_from_the_rows(
    http: httpx.AsyncClient, headers: dict[str, str], apim: None, cloud: FastAPI
) -> None:
    await _service(http, headers)
    await _api(http, headers)
    await call(http, "PUT", f"{PATH}/shop/apis/pets/operations/get", headers, APIM, body=OPERATION)
    async with cloud.state.sessions.begin() as session:
        gateways = await azure_routes.gateways(session)
    (route,) = gateways["shop/pets"]
    assert route.method == "GET" and route.template == "/{id}"
    assert isinstance(route.action, proxy.Forward)
    assert route.action.targets == ("https://backend.example.com/pets",)
    assert route.action.append is True


async def test_the_gateway_address_uses_the_proxy_port(
    http: httpx.AsyncClient, headers: dict[str, str], apim: None
) -> None:
    await _service(http, headers)
    got = await call(http, "GET", f"{PATH}/shop", headers, APIM)
    port = network_settings().network_proxy_port
    assert got.json()["properties"]["gatewayUrl"] == f"http://127.0.0.1:{port}/gateway/shop"


async def test_an_api_of_another_service_is_not_found(
    http: httpx.AsyncClient, headers: dict[str, str], apim: None
) -> None:
    missing = await call(http, "GET", f"{PATH}/nothing/apis", headers, APIM)
    assert missing.status_code == 404
    assert error_code(missing) == "ResourceNotFound"


async def test_a_service_keeps_its_settings_and_drops_its_read_only_ones(
    http: httpx.AsyncClient, headers: dict[str, str], apim: None
) -> None:
    body = {
        "location": "local",
        "sku": {"name": "Developer", "capacity": 1},
        "properties": {
            "publisherEmail": "owner@example.com",
            "publisherName": "Owner",
            "gatewayUrl": "https://elsewhere.example.com",
            "enableClientCertificate": False,
            "virtualNetworkType": None,
        },
    }
    made = await call(http, "PUT", f"{PATH}/shop", headers, APIM, body=body)
    assert made.status_code == 201, made.text
    assert made.json()["properties"]["gatewayUrl"].endswith("/gateway/shop")
    again = await call(http, "PUT", f"{PATH}/shop", headers, APIM, body=SERVICE)
    assert again.status_code == 200


async def test_a_path_that_is_not_a_service_is_not_found(
    http: httpx.AsyncClient, headers: dict[str, str], apim: None
) -> None:
    other = await call(http, "GET", f"{BASE}/Microsoft.ApiManagement/other", headers, APIM)
    assert error_code(other) == "NotFound"
    no_scope = await http.get(
        "/providers/Microsoft.ApiManagement/service",
        params={"api-version": APIM},
        headers=headers,
    )
    assert no_scope.status_code == 404
    put_list = await call(http, "PUT", PATH, headers, APIM, body=SERVICE)
    assert put_list.status_code == 404


async def test_an_api_and_an_operation_keep_their_stored_parts_only(
    http: httpx.AsyncClient, headers: dict[str, str], apim: None
) -> None:
    await _service(http, headers)
    api = {
        "properties": {
            "path": "pets",
            "serviceUrl": "https://backend.example.com/pets",
            "protocols": ["http"],
            "apiRevision": "1",
            "isOnline": True,
        }
    }
    assert (await _api(http, headers, api)).status_code == 201
    assert (
        await call(http, "POST", f"{PATH}/shop/apis/pets", headers, APIM, body={})
    ).status_code == 404
    operation = {
        "properties": {
            "displayName": "Get",
            "method": "get",
            "urlTemplate": "/{id}",
            "provisioningState": "Succeeded",
            "policies": {},
        }
    }
    op_path = f"{PATH}/shop/apis/pets/operations/get"
    made = await call(http, "PUT", op_path, headers, APIM, body=operation)
    assert made.status_code == 201, made.text
    assert (await call(http, "PUT", op_path, headers, APIM, body=operation)).status_code == 200
    refused = await call(http, "POST", op_path, headers, APIM, body={})
    assert refused.status_code == 404
