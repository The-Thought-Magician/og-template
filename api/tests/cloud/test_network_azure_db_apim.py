"""Azure API Management over the HTTP door, against the database: services, APIs and operations
made,
read, listed, changed and deleted, each refusal of those calls, their limits, and the gateway routes
they make for our proxy. No Azure account is called."""

from typing import Any
from urllib.parse import urlsplit

import httpx
import pytest
from fastapi import FastAPI

from app.cloud.network import azure_routes, proxy
from app.cloud.network.settings_amazon import network_settings

from .network_azure_support import (  # noqa: F401 (the fixtures are used by name)
    APIM,
    BASE,
    SUB,
    call,
    creds,
    error_code,
    headers,
    http,
    reset_settings,
    switch,
)

PATH = f"{BASE}/Microsoft.ApiManagement/service"
OTHER = f"/subscriptions/{SUB}/resourceGroups/rg-other/providers/Microsoft.ApiManagement/service"
API = f"{PATH}/shop/apis/pets"
OP = f"{PATH}/shop/apis/pets/operations/get"
SERVICE = {
    "location": "local",
    "sku": {"name": "Developer", "capacity": 1},
    "properties": {"publisherEmail": "owner@example.com", "publisherName": "Owner"},
}
API_PROPS: dict[str, Any] = {
    "path": "pets",
    "displayName": "Pets",
    "serviceUrl": "https://backend.example.com/pets",
    "protocols": ["http"],
}
OP_PROPS: dict[str, Any] = {"displayName": "Get", "method": "get", "urlTemplate": "/{id}"}
SERVICE_CASES = [
    ({"location": "westeurope"}, "LocationNotAvailableForResourceType"),
    ({"sku": {"name": "Isolated", "capacity": 1}}, "NotSupported"),
    ({"sku": {"name": "Premium", "capacity": 2}}, "NotSupported"),
    ({"sku": "Developer"}, "InvalidRequestContent"),
    ({"sku": None}, "InvalidRequestContent"),
    (
        {"properties": {"publisherEmail": "not-an-email", "publisherName": "Owner"}},
        "InvalidRequestContent",
    ),
    ({"properties": {"publisherName": "Owner"}}, "InvalidRequestContent"),
    (
        {
            "properties": {
                "publisherEmail": "owner@example.com",
                "publisherName": "Owner",
                "virtualNetworkType": "Internal",
            }
        },
        "NotSupported",
    ),
    (
        {
            "properties": {
                "publisherEmail": "owner@example.com",
                "publisherName": "Owner",
                "restore": True,
            }
        },
        "NotSupported",
    ),
    (
        {
            "properties": {
                "publisherEmail": "owner@example.com",
                "publisherName": "Owner",
                "certificates": [{}],
            }
        },
        "NotSupported",
    ),
    ({"tags": ["team"]}, "InvalidRequestContent"),
    ({"identity": {"type": "SystemAssigned"}}, "NotSupported"),
]
API_CASES = [
    ({"protocols": ["https"]}, "NotSupported"),
    ({"subscriptionRequired": True}, "NotSupported"),
    ({"apiType": "soap"}, "NotSupported"),
    ({"policies": "<policies/>"}, "NotSupported"),
    ({"serviceUrl": "http://backend.example.com/pets"}, "InvalidRequestContent"),
    ({"serviceUrl": "https://user:pw@backend.example.com/pets"}, "InvalidRequestContent"),
    ({"serviceUrl": "https://127.0.0.1/pets"}, "InvalidRequestContent"),
    ({"serviceUrl": 5}, "InvalidRequestContent"),
    ({"path": "bad path"}, "InvalidRequestContent"),
    ({"path": 5}, "InvalidRequestContent"),
]
OP_CASES = [
    ({"method": "FETCH"}, "InvalidRequestContent"),
    ({"method": ["GET"]}, "InvalidRequestContent"),
    ({"urlTemplate": "id"}, "InvalidRequestContent"),
    ({"urlTemplate": "/{id"}, "InvalidRequestContent"),
    ({"urlTemplate": "/a b"}, "InvalidRequestContent"),
    ({"displayName": ""}, "InvalidRequestContent"),
    ({"policies": "<policies/>"}, "NotSupported"),
    ({"foo": 1}, "NotSupported"),
]


@pytest.fixture
def apim(monkeypatch: pytest.MonkeyPatch) -> None:
    switch(monkeypatch, "NETWORK_GATEWAYS_ENABLED")


async def _service(
    http: httpx.AsyncClient, headers: dict[str, str], name: str = "shop", body: Any = SERVICE
) -> httpx.Response:
    return await call(http, "PUT", f"{PATH}/{name}", headers, APIM, body=body)


async def _api(
    http: httpx.AsyncClient,
    headers: dict[str, str],
    props: dict[str, Any] = API_PROPS,
    path: str = API,
) -> httpx.Response:
    return await call(http, "PUT", path, headers, APIM, body={"properties": props})


async def _op(
    http: httpx.AsyncClient,
    headers: dict[str, str],
    props: dict[str, Any] = OP_PROPS,
    path: str = OP,
) -> httpx.Response:
    return await call(http, "PUT", path, headers, APIM, body={"properties": props})


async def _next(http: httpx.AsyncClient, headers: dict[str, str], body: dict[str, Any]) -> Any:
    parts = urlsplit(body["nextLink"])
    response = await http.get(f"{parts.path}?{parts.query}", headers=headers)
    assert response.status_code == 200, response.text
    return response.json()


async def test_a_service_is_made_read_listed_changed_and_deleted(
    http: httpx.AsyncClient, headers: dict[str, str], apim: None
) -> None:
    made = await _service(http, headers)
    assert made.status_code == 201
    port = network_settings().network_proxy_port
    assert made.json()["properties"]["gatewayUrl"] == f"http://127.0.0.1:{port}/gateway/shop"
    got = await call(http, "GET", f"{PATH}/shop", headers, APIM)
    assert got.json()["sku"] == {"name": "Developer", "capacity": 1}
    listed = await call(http, "GET", PATH, headers, APIM)
    assert [item["name"] for item in listed.json()["value"]] == ["shop"]
    tagged = await call(
        http, "PATCH", f"{PATH}/shop", headers, APIM, body={"tags": {"team": "web"}}
    )
    assert tagged.json()["tags"] == {"team": "web"}
    changed = await call(
        http,
        "PATCH",
        f"{PATH}/shop",
        headers,
        APIM,
        body={
            "sku": {"name": "Standard", "capacity": 1},
            "properties": {"publisherName": "Shop"},
        },
    )
    assert changed.json()["sku"]["name"] == "Standard"
    assert changed.json()["properties"]["publisherName"] == "Shop"
    gone = await call(http, "DELETE", f"{PATH}/shop", headers, APIM)
    assert gone.status_code == 200
    missing = await call(http, "GET", f"{PATH}/shop", headers, APIM)
    assert missing.status_code == 404


async def test_services_are_listed_by_group_and_by_subscription_with_paging(
    http: httpx.AsyncClient, headers: dict[str, str], apim: None
) -> None:
    await _service(http, headers, "shop")
    await _service(http, headers, "cafe")
    first = await call(http, "GET", PATH, headers, APIM, extra={"$top": "1"})
    assert [item["name"] for item in first.json()["value"]] == ["cafe"]
    second = await _next(http, headers, first.json())
    assert [item["name"] for item in second["value"]] == ["shop"]
    everywhere = await call(
        http,
        "GET",
        f"/subscriptions/{SUB}/providers/Microsoft.ApiManagement/service",
        headers,
        APIM,
    )
    assert len(everywhere.json()["value"]) == 2


async def test_a_service_in_another_group_is_not_seen_and_cannot_be_taken(
    http: httpx.AsyncClient, headers: dict[str, str], apim: None
) -> None:
    assert (await _service(http, headers)).status_code == 201
    taken = await call(http, "PUT", f"{OTHER}/shop", headers, APIM, body=SERVICE)
    assert taken.status_code == 409
    assert error_code(taken) == "Conflict"
    seen = await call(http, "GET", f"{OTHER}/shop", headers, APIM)
    assert seen.status_code == 404
    gone = await call(http, "DELETE", f"{OTHER}/shop", headers, APIM)
    assert gone.status_code == 404
    listed = await call(http, "GET", OTHER, headers, APIM)
    assert listed.json()["value"] == []


async def test_a_service_call_that_is_not_built_or_has_a_bad_name_is_refused(
    http: httpx.AsyncClient, headers: dict[str, str], apim: None
) -> None:
    assert (await _service(http, headers)).status_code == 201
    posted = await call(http, "POST", f"{PATH}/shop", headers, APIM)
    assert posted.status_code == 404
    backup = await call(http, "POST", f"{PATH}/shop/backup", headers, APIM)
    assert backup.status_code == 400
    assert error_code(backup) == "NotSupported"
    short = await call(http, "GET", f"{PATH}/s", headers, APIM)
    assert short.status_code == 400
    assert error_code(short) == "InvalidResourceName"
    no_group = await call(
        http,
        "PUT",
        f"/subscriptions/{SUB}/providers/Microsoft.ApiManagement/service/cafe",
        headers,
        APIM,
        body=SERVICE,
    )
    assert no_group.status_code == 404


async def test_a_service_body_the_server_cannot_keep_is_refused(
    http: httpx.AsyncClient, headers: dict[str, str], apim: None
) -> None:
    for change, code in SERVICE_CASES:
        response = await _service(http, headers, "cafe", SERVICE | change)
        assert response.status_code == 400, change
        assert error_code(response) == code, change
    missing = await call(http, "GET", f"{PATH}/cafe", headers, APIM)
    assert missing.status_code == 404


async def test_a_service_patch_and_delete_check_the_location_the_members_and_the_etag(
    http: httpx.AsyncClient, headers: dict[str, str], apim: None
) -> None:
    made = await _service(http, headers)
    etag = made.json()["etag"]
    wrong = headers | {"if-match": "old"}
    moved = await call(
        http, "PATCH", f"{PATH}/shop", headers, APIM, body={"location": "westeurope"}
    )
    assert moved.status_code == 400
    assert error_code(moved) == "LocationNotAvailableForResourceType"
    unknown = await call(
        http, "PATCH", f"{PATH}/shop", headers, APIM, body={"identity": {"type": "x"}}
    )
    assert error_code(unknown) == "NotSupported"
    capacity = await call(
        http,
        "PATCH",
        f"{PATH}/shop",
        headers,
        APIM,
        body={"sku": {"name": "Developer", "capacity": 3}},
    )
    assert error_code(capacity) == "NotSupported"
    stale = await call(http, "PATCH", f"{PATH}/shop", wrong, APIM, body={"tags": {}})
    assert stale.status_code == 412
    gone = await call(http, "DELETE", f"{PATH}/shop", wrong, APIM)
    assert gone.status_code == 412
    ok = await call(http, "DELETE", f"{PATH}/shop", headers | {"if-match": etag}, APIM)
    assert ok.status_code == 200


async def test_the_service_limit_is_checked(
    http: httpx.AsyncClient, headers: dict[str, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    switch(monkeypatch, "NETWORK_GATEWAYS_ENABLED", NETWORK_AZURE_SERVICE_LIMIT="1")
    assert (await _service(http, headers, "shop")).status_code == 201
    full = await _service(http, headers, "cafe")
    assert full.status_code == 409
    assert error_code(full) == "QuotaExceeded"


async def test_an_api_is_made_read_listed_changed_and_deleted(
    http: httpx.AsyncClient, headers: dict[str, str], apim: None
) -> None:
    assert (await _service(http, headers)).status_code == 201
    made = await _api(http, headers)
    assert made.status_code == 201
    assert made.json()["properties"]["path"] == "pets"
    assert made.json()["properties"]["provisioningState"] == "Succeeded"
    assert (await call(http, "GET", API, headers, APIM)).status_code == 200
    listed = await call(http, "GET", f"{PATH}/shop/apis", headers, APIM)
    assert [item["name"] for item in listed.json()["value"]] == ["pets"]
    renamed = await call(
        http, "PATCH", API, headers, APIM, body={"properties": {"displayName": "Pet shop"}}
    )
    assert renamed.json()["properties"]["displayName"] == "Pet shop"
    assert renamed.json()["properties"]["path"] == "pets"
    moved = await call(http, "PATCH", API, headers, APIM, body={"properties": {"path": "animals"}})
    assert moved.json()["properties"]["path"] == "animals"
    gone = await call(http, "DELETE", API, headers, APIM)
    assert gone.status_code == 200
    assert (await call(http, "GET", API, headers, APIM)).status_code == 404


async def test_an_api_path_is_unique_in_its_service(
    http: httpx.AsyncClient, headers: dict[str, str], apim: None
) -> None:
    assert (await _service(http, headers)).status_code == 201
    assert (await _api(http, headers)).status_code == 201
    cats = API_PROPS | {"path": "cats"}
    taken = await _api(http, headers, API_PROPS | {"path": "pets"}, f"{PATH}/shop/apis/cats")
    assert taken.status_code == 409
    assert error_code(taken) == "Conflict"
    assert (await _api(http, headers)).status_code == 200
    assert (await _api(http, headers, cats, f"{PATH}/shop/apis/cats")).status_code == 201
    clash = await call(
        http,
        "PATCH",
        f"{PATH}/shop/apis/cats",
        headers,
        APIM,
        body={"properties": {"path": "pets"}},
    )
    assert clash.status_code == 409


async def test_an_api_needs_a_path_and_a_backend(
    http: httpx.AsyncClient, headers: dict[str, str], apim: None
) -> None:
    assert (await _service(http, headers)).status_code == 201
    no_backend = await _api(http, headers, {"path": "pets"})
    assert no_backend.status_code == 400
    assert error_code(no_backend) == "InvalidRequestContent"
    no_path = await _api(http, headers, {"serviceUrl": "https://backend.example.com/pets"})
    assert no_path.status_code == 400
    assert error_code(no_path) == "InvalidRequestContent"


@pytest.mark.parametrize(("change", "code"), API_CASES)
async def test_an_api_value_that_cannot_be_run_is_refused(
    http: httpx.AsyncClient,
    headers: dict[str, str],
    apim: None,
    change: dict[str, Any],
    code: str,
) -> None:
    assert (await _service(http, headers)).status_code == 201
    response = await _api(http, headers, API_PROPS | change)
    assert response.status_code == 400, change
    assert error_code(response) == code
    assert (await call(http, "GET", API, headers, APIM)).status_code == 404


async def test_an_api_patch_keeps_the_rest_and_refuses_a_backend_it_cannot_take(
    http: httpx.AsyncClient, headers: dict[str, str], apim: None
) -> None:
    assert (await _service(http, headers)).status_code == 201
    assert (await _api(http, headers)).status_code == 201
    nulled = await call(
        http, "PATCH", API, headers, APIM, body={"properties": {"serviceUrl": None}}
    )
    assert nulled.status_code == 400
    assert error_code(nulled) == "InvalidRequestContent"
    numbered = await call(http, "PATCH", API, headers, APIM, body={"properties": {"serviceUrl": 5}})
    assert numbered.status_code == 400
    required = await call(
        http, "PATCH", API, headers, APIM, body={"properties": {"subscriptionRequired": True}}
    )
    assert required.status_code == 400
    assert error_code(required) == "NotSupported"
    moved = await call(
        http,
        "PATCH",
        API,
        headers,
        APIM,
        body={"properties": {"serviceUrl": "https://other.example.com/x"}},
    )
    assert moved.status_code == 200
    assert moved.json()["properties"]["serviceUrl"] == "https://other.example.com/x"


async def test_an_api_keeps_its_etag_check(
    http: httpx.AsyncClient, headers: dict[str, str], apim: None
) -> None:
    assert (await _service(http, headers)).status_code == 201
    etag = (await _api(http, headers)).json()["etag"]
    wrong = headers | {"if-match": "old"}
    stale = await call(http, "PATCH", API, wrong, APIM, body={"properties": {"displayName": "x"}})
    assert stale.status_code == 412
    gone = await call(http, "DELETE", API, wrong, APIM)
    assert gone.status_code == 412
    ok = await call(http, "DELETE", API, headers | {"if-match": etag}, APIM)
    assert ok.status_code == 200


async def test_an_operation_is_made_read_listed_changed_and_deleted(
    http: httpx.AsyncClient, headers: dict[str, str], apim: None
) -> None:
    assert (await _service(http, headers)).status_code == 201
    assert (await _api(http, headers)).status_code == 201
    made = await _op(http, headers)
    assert made.status_code == 201
    assert made.json()["properties"]["method"] == "GET"
    assert (await call(http, "GET", OP, headers, APIM)).status_code == 200
    listed = await call(http, "GET", f"{API}/operations", headers, APIM)
    assert [item["name"] for item in listed.json()["value"]] == ["get"]
    changed = await call(
        http,
        "PATCH",
        OP,
        headers,
        APIM,
        body={"properties": {"displayName": "Fetch", "method": "post", "urlTemplate": "/{id}/x"}},
    )
    assert changed.json()["properties"]["method"] == "POST"
    assert changed.json()["properties"]["urlTemplate"] == "/{id}/x"
    gone = await call(http, "DELETE", OP, headers, APIM)
    assert gone.status_code == 200
    assert (await call(http, "GET", OP, headers, APIM)).status_code == 404


@pytest.mark.parametrize(("change", "code"), OP_CASES)
async def test_an_operation_value_that_cannot_be_run_is_refused(
    http: httpx.AsyncClient,
    headers: dict[str, str],
    apim: None,
    change: dict[str, Any],
    code: str,
) -> None:
    assert (await _service(http, headers)).status_code == 201
    assert (await _api(http, headers)).status_code == 201
    response = await _op(http, headers, OP_PROPS | change)
    assert response.status_code == 400, change
    assert error_code(response) == code
    bad_name = await _op(http, headers, path=f"{API}/operations/-x")
    assert bad_name.status_code == 400
    assert error_code(bad_name) == "InvalidResourceName"


async def test_an_operation_method_and_template_are_unique_in_one_api(
    http: httpx.AsyncClient, headers: dict[str, str], apim: None
) -> None:
    assert (await _service(http, headers)).status_code == 201
    assert (await _api(http, headers)).status_code == 201
    assert (await _op(http, headers)).status_code == 201
    taken = await _op(http, headers, path=f"{API}/operations/fetch")
    assert taken.status_code == 409
    assert error_code(taken) == "Conflict"
    other = await _op(http, headers, OP_PROPS | {"method": "post"}, f"{API}/operations/fetch")
    assert other.status_code == 201
    clash = await call(
        http,
        "PATCH",
        f"{API}/operations/fetch",
        headers,
        APIM,
        body={"properties": {"method": "get"}},
    )
    assert clash.status_code == 409


async def test_the_api_and_operation_limits_are_checked(
    http: httpx.AsyncClient, headers: dict[str, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    switch(monkeypatch, "NETWORK_GATEWAYS_ENABLED", NETWORK_AZURE_API_LIMIT="1")
    assert (await _service(http, headers)).status_code == 201
    assert (await _api(http, headers)).status_code == 201
    full = await _api(http, headers, API_PROPS | {"path": "cats"}, f"{PATH}/shop/apis/cats")
    assert full.status_code == 409
    assert error_code(full) == "QuotaExceeded"
    assert (await _op(http, headers)).status_code == 201
    full_op = await _op(http, headers, OP_PROPS | {"method": "post"}, f"{API}/operations/post")
    assert full_op.status_code == 409
    assert error_code(full_op) == "QuotaExceeded"


async def test_an_api_and_its_operations_make_the_gateway_routes_and_go_with_the_api(
    http: httpx.AsyncClient, headers: dict[str, str], cloud: FastAPI, apim: None
) -> None:
    assert (await _service(http, headers)).status_code == 201
    assert (await _api(http, headers)).status_code == 201
    assert (await _op(http, headers)).status_code == 201
    async with cloud.state.sessions.begin() as session:
        found = await azure_routes.gateways(session)
    assert list(found) == ["shop/pets"]
    (route,) = found["shop/pets"]
    assert route.method == "GET"
    assert route.template == "/{id}"
    assert isinstance(route.action, proxy.Forward)
    assert route.action.targets == ("https://backend.example.com/pets",)
    gone = await call(http, "DELETE", API, headers, APIM)
    assert gone.status_code == 200
    async with cloud.state.sessions.begin() as session:
        assert await azure_routes.gateways(session) == {}
    assert (await _api(http, headers)).status_code == 201
    assert (await call(http, "GET", OP, headers, APIM)).status_code == 404


async def test_an_unknown_api_operation_or_sub_call_is_refused(
    http: httpx.AsyncClient, headers: dict[str, str], apim: None
) -> None:
    assert (await _service(http, headers)).status_code == 201
    assert (await _api(http, headers)).status_code == 201
    no_service = await call(http, "GET", f"{PATH}/nope/apis", headers, APIM)
    assert no_service.status_code == 404
    assert error_code(no_service) == "ResourceNotFound"
    no_api = await call(http, "GET", f"{PATH}/shop/apis/none", headers, APIM)
    assert error_code(no_api) == "ResourceNotFound"
    no_op = await call(http, "GET", f"{PATH}/shop/apis/pets/operations/none", headers, APIM)
    assert error_code(no_op) == "ResourceNotFound"
    no_ops = await call(http, "GET", f"{PATH}/shop/apis/none/operations", headers, APIM)
    assert error_code(no_ops) == "ResourceNotFound"
    posted = await call(http, "POST", f"{PATH}/shop/apis", headers, APIM)
    assert posted.status_code == 404
    posted_ops = await call(http, "POST", f"{API}/operations", headers, APIM)
    assert posted_ops.status_code == 400
    assert error_code(posted_ops) == "NotSupported"
    schemas = await call(http, "GET", f"{API}/schemas", headers, APIM)
    assert schemas.status_code == 400
    assert error_code(schemas) == "NotSupported"


async def test_an_api_call_keeps_the_service_scope(
    http: httpx.AsyncClient, headers: dict[str, str], apim: None
) -> None:
    assert (await _service(http, headers)).status_code == 201
    assert (await _api(http, headers)).status_code == 201
    seen = await call(http, "GET", f"{OTHER}/shop/apis/pets", headers, APIM)
    assert seen.status_code == 404
    made = await call(
        http,
        "PUT",
        f"{OTHER}/shop/apis/cats",
        headers,
        APIM,
        body={"properties": API_PROPS | {"path": "cats"}},
    )
    assert made.status_code == 404
