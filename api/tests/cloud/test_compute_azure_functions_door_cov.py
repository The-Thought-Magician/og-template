"""Azure Functions through the server's door: the switch, the bearer token of the resource manager
and its audience, function apps (made, read, listed, changed, given settings, stopped, deleted),
their functions and keys, the host keys, the prefix a key may use, and the refusal of each body
and name. Calls go through the cloud app, as Azure's resource manager sends them; no Azure account
is called."""

from collections.abc import Iterator
from typing import Any

import httpx
import pytest
from fastapi import FastAPI

from app.cloud.call import Refused
from app.cloud.compute import azure_functions as functions
from app.cloud.compute import azure_functions_arm as arm
from app.cloud.compute.settings_azure import azure_functions_settings
from app.cloud.keys import make_azure
from app.config import Settings
from tests.cloud.network_azure_support import bearer, call, http  # noqa: F401 (the fixture is used by name)

SUB = "0f6c1b2a-3d4e-4f50-8a6b-7c8d9e0f1a2b"
GROUP = "rg-fn"
SITES = f"/subscriptions/{SUB}/resourceGroups/{GROUP}/providers/Microsoft.Web/sites"
SITE = {"location": "westus", "kind": "functionapp", "properties": {"httpsOnly": True}}
API = arm.API_VERSION
STORAGE_SCOPE = "https://storage.azure.com/.default"


@pytest.fixture
def switch(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """Azure Functions on, in the environment. The settings are read again for each test."""
    monkeypatch.setenv("CLOUD_AZURE_FUNCTIONS", "true")
    azure_functions_settings.cache_clear()
    yield
    azure_functions_settings.cache_clear()


async def make_key(cloud: FastAPI, settings: Settings, functions_prefix: str) -> dict[str, str]:
    """A new Azure key whose function prefix is the one given, as the owner's key would be."""
    async with cloud.state.sessions.begin() as session:
        text = await make_azure(session, settings, None, functions=functions_prefix)
    return dict(line.split("=", 1) for line in text.splitlines())


@pytest.fixture
async def owner(cloud: FastAPI, cloud_settings: Settings) -> dict[str, str]:
    """A key that may use every function app, as the owner's key may."""
    return await make_key(cloud, cloud_settings, "")


@pytest.fixture
async def headers(http: httpx.AsyncClient, owner: dict[str, str]) -> dict[str, str]:
    return await bearer(http, owner)


def problem(response: httpx.Response) -> tuple[int, str, str]:
    error = response.json()["error"]
    return response.status_code, error["code"], error["message"]


async def storage_token(http: httpx.AsyncClient, creds: dict[str, str]) -> dict[str, str]:
    """A token for the storage audience, which a function app call must refuse."""
    response = await http.post(
        f"/{creds['AZURE_TENANT_ID']}/oauth2/v2.0/token",
        data={
            "grant_type": "client_credentials",
            "client_id": creds["AZURE_CLIENT_ID"],
            "client_secret": creds["AZURE_CLIENT_SECRET"],
            "scope": STORAGE_SCOPE,
        },
    )
    assert response.status_code == 200, response.text
    return {"authorization": f"Bearer {response.json()['access_token']}"}


async def make_site(http: httpx.AsyncClient, headers: dict[str, str], name: str) -> None:
    response = await call(http, "PUT", f"{SITES}/{name}", headers, API, SITE)
    assert response.status_code == 200, response.text


async def test_functions_are_off_until_their_switch_is_on(http: httpx.AsyncClient) -> None:
    response = await call(http, "GET", f"{SITES}/app-one", {}, API)
    assert problem(response) == (409, "FeatureNotEnabled", functions.NOT_ON.message)


async def test_a_call_needs_a_bearer_token_for_the_resource_manager(
    http: httpx.AsyncClient, switch: None, owner: dict[str, str]
) -> None:
    missing = await call(http, "GET", f"{SITES}/app-one", {}, API)
    assert problem(missing) == (
        401,
        "AuthenticationFailed",
        "Send a bearer token from the Microsoft login.",
    )
    other = await storage_token(http, owner)
    wrong = await call(http, "GET", f"{SITES}/app-one", other, API)
    assert problem(wrong) == (401, "AuthenticationFailed", "The token is for another resource.")


async def test_a_function_app_is_made_read_listed_changed_stopped_and_deleted(
    http: httpx.AsyncClient, switch: None, headers: dict[str, str]
) -> None:
    await make_site(http, headers, "app-one")
    got = (await call(http, "GET", f"{SITES}/app-one", headers, API)).json()
    assert got["name"] == "app-one" and got["properties"]["httpsOnly"] is True

    tagged = await call(http, "PATCH", f"{SITES}/app-one", headers, API, {"tags": {"env": "dev"}})
    assert tagged.json()["tags"] == {"env": "dev"}
    changed = await call(
        http,
        "PATCH",
        f"{SITES}/app-one",
        headers,
        API,
        {
            "properties": {
                "httpsOnly": False,
                "siteConfig": {"appSettings": [{"name": "MODE", "value": "fast"}]},
            }
        },
    )
    assert changed.json()["properties"]["httpsOnly"] is False
    settings = await call(http, "POST", f"{SITES}/app-one/config/appsettings/list", headers, API)
    assert settings.json() == {"properties": {"MODE": "fast"}}
    only_settings = {
        "properties": {"siteConfig": {"appSettings": [{"name": "MODE", "value": "slow"}]}}
    }
    await call(http, "PATCH", f"{SITES}/app-one", headers, API, only_settings)
    slow = await call(http, "POST", f"{SITES}/app-one/config/appsettings/list", headers, API)
    assert slow.json() == {"properties": {"MODE": "slow"}}
    only_https = await call(
        http, "PATCH", f"{SITES}/app-one", headers, API, {"properties": {"httpsOnly": True}}
    )
    assert only_https.json()["properties"]["httpsOnly"] is True

    await call(http, "POST", f"{SITES}/app-one/stop", headers, API)
    stopped = (await call(http, "GET", f"{SITES}/app-one", headers, API)).json()
    assert stopped["properties"]["state"] == "Stopped"
    await call(http, "POST", f"{SITES}/app-one/restart", headers, API)
    running = (await call(http, "GET", f"{SITES}/app-one", headers, API)).json()
    assert running["properties"]["state"] == "Running"

    in_group = (await call(http, "GET", SITES, headers, API)).json()
    assert [item["name"] for item in in_group["value"]] == ["app-one"]
    everywhere = await call(
        http, "GET", f"/subscriptions/{SUB}/providers/Microsoft.Web/sites", headers, API
    )
    assert [item["name"] for item in everywhere.json()["value"]] == ["app-one"]

    deleted = await call(http, "DELETE", f"{SITES}/app-one", headers, API)
    assert deleted.status_code == 200
    gone = await call(http, "GET", f"{SITES}/app-one", headers, API)
    assert problem(gone)[:2] == (404, "ResourceNotFound")


async def test_an_app_address_must_name_its_resource_group(
    http: httpx.AsyncClient, switch: None, headers: dict[str, str]
) -> None:
    response = await call(
        http, "GET", f"/subscriptions/{SUB}/providers/Microsoft.Web/sites/app-one", headers, API
    )
    assert problem(response) == (
        400,
        "InvalidUri",
        "The address names no Azure Functions operation on this machine.",
    )


async def test_an_existing_app_keeps_its_location_and_kind_and_a_kind_must_be_a_function_app(
    http: httpx.AsyncClient, switch: None, headers: dict[str, str]
) -> None:
    await make_site(http, headers, "app-two")
    again = await call(
        http, "PUT", f"{SITES}/app-two", headers, API, SITE | {"tags": {"team": "a"}}
    )
    assert again.status_code == 200 and again.json()["tags"] == {"team": "a"}
    moved = await call(http, "PUT", f"{SITES}/app-two", headers, API, SITE | {"location": "eastus"})
    assert problem(moved) == (
        400,
        "InvalidRequestContent",
        "The location and kind of a function app cannot change.",
    )
    not_a_function_app = await call(
        http, "PUT", f"{SITES}/app-three", headers, API, SITE | {"kind": "app"}
    )
    assert problem(not_a_function_app) == (
        400,
        "InvalidRequestContent",
        "Only function apps are built here; kind must name functionapp.",
    )


@pytest.mark.parametrize(
    "body",
    [
        None,
        ["not", "an", "object"],
        {"location": 5, "kind": "functionapp"},
        {"location": "westus", "kind": "functionapp", "extra": 1},
        SITE | {"properties": {"httpsOnly": "yes"}},
        SITE | {"properties": {"siteConfig": ["not", "an", "object"]}},
        SITE | {"properties": {"siteConfig": {"appSettings": ["not a pair"]}}},
    ],
)
async def test_a_bad_site_body_is_refused_and_no_app_is_made(
    http: httpx.AsyncClient, switch: None, headers: dict[str, str], body: Any
) -> None:
    response = await call(http, "PUT", f"{SITES}/app-bad", headers, API, body)
    assert response.status_code == 400
    assert response.json()["error"]["code"] == "InvalidRequestContent"
    assert (await call(http, "GET", f"{SITES}/app-bad", headers, API)).status_code == 404


async def test_a_key_may_use_only_the_apps_named_with_its_prefix(
    cloud: FastAPI,
    http: httpx.AsyncClient,
    switch: None,
    cloud_settings: Settings,
) -> None:
    limited = await make_key(cloud, cloud_settings, "app-")
    headers = await bearer(http, limited)
    await make_site(http, headers, "app-mine")
    denied = await call(http, "PUT", f"{SITES}/other-app", headers, API, SITE)
    assert problem(denied) == (
        403,
        "AuthorizationFailed",
        "This key may not use that function app.",
    )


async def test_functions_are_made_read_listed_changed_and_deleted(
    http: httpx.AsyncClient, switch: None, headers: dict[str, str]
) -> None:
    await make_site(http, headers, "app-f")
    fn = f"{SITES}/app-f/functions/fn-one"
    body = {"properties": {"language": "python", "files": {"main.py": "print(1)"}}}
    created = await call(http, "PUT", fn, headers, API, body)
    assert created.status_code == 201 and created.json()["properties"]["language"] == "python"

    changed = await call(
        http, "PUT", fn, headers, API, {"kind": "functionapp", "properties": {"language": "node"}}
    )
    assert changed.json()["properties"]["language"] == "node"
    listed = (await call(http, "GET", f"{SITES}/app-f/functions", headers, API)).json()
    assert [item["name"] for item in listed["value"]] == ["app-f/fn-one"]
    keys = (await call(http, "POST", f"{fn}/listkeys", headers, API)).json()
    assert list(keys["properties"]) == ["default"]

    deleted = await call(http, "DELETE", fn, headers, API)
    assert deleted.status_code == 204
    assert problem(await call(http, "GET", fn, headers, API))[:2] == (404, "ResourceNotFound")


@pytest.mark.parametrize(
    "body",
    [
        {"kind": "app", "properties": {}},
        {"properties": ["not", "an", "object"]},
        {"properties": {"files": {f"f{n}.py": "x" for n in range(65)}}},
        {"properties": {"files": {"main.py": 5}}},
        {"properties": {"files": {"n" * 257: "x"}}},
        {"properties": {"config": {"big": "x" * (256 * 1024)}}},
    ],
)
async def test_a_function_body_past_its_limits_is_refused(
    http: httpx.AsyncClient, switch: None, headers: dict[str, str], body: dict[str, Any]
) -> None:
    await make_site(http, headers, "app-limits")
    response = await call(http, "PUT", f"{SITES}/app-limits/functions/fn-x", headers, API, body)
    assert response.status_code in (400, 413)
    assert response.json()["error"]["code"] in ("InvalidRequestContent", "RequestEntityTooLarge")


async def test_the_most_functions_an_app_holds_is_enforced(
    http: httpx.AsyncClient, switch: None, headers: dict[str, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("CLOUD_AZURE_FUNCTIONS_MAX_FUNCTIONS", "1")
    azure_functions_settings.cache_clear()
    await make_site(http, headers, "app-q")
    first = await call(http, "PUT", f"{SITES}/app-q/functions/fn-a", headers, API, {})
    assert first.status_code == 201
    second = await call(http, "PUT", f"{SITES}/app-q/functions/fn-b", headers, API, {})
    assert problem(second)[:2] == (409, "QuotaExceeded")


async def test_function_keys_are_listed_set_and_removed(
    http: httpx.AsyncClient, switch: None, headers: dict[str, str]
) -> None:
    await make_site(http, headers, "app-k")
    fn = f"{SITES}/app-k/functions/fn-k"
    await call(http, "PUT", fn, headers, API, {})
    key = f"{fn}/keys/mykey1"
    made = await call(http, "PUT", key, headers, API, {"value": "secret-value-123"})
    assert made.status_code == 201 and made.json() == {
        "name": "mykey1",
        "value": "secret-value-123",
    }
    replaced = await call(http, "PUT", key, headers, API, {"value": "another-value-456"})
    assert replaced.status_code == 200
    listed = (await call(http, "POST", f"{fn}/listkeys", headers, API)).json()
    assert listed["properties"]["mykey1"] == "another-value-456"

    generated = await call(http, "PUT", f"{fn}/keys/mykey2", headers, API, {})
    assert generated.status_code == 201 and len(generated.json()["value"]) >= 8
    renamed = await call(
        http, "PUT", f"{fn}/keys/mykey3", headers, API, {"name": "other", "value": "value-789"}
    )
    assert problem(renamed) == (
        400,
        "InvalidRequestContent",
        "The key name in the body must match the address.",
    )
    bad_value = await call(http, "PUT", f"{fn}/keys/mykey4", headers, API, {"value": "bad value!"})
    assert problem(bad_value)[:2] == (400, "InvalidRequestContent")

    removed = await call(http, "DELETE", key, headers, API)
    assert removed.status_code == 204
    assert problem(await call(http, "DELETE", key, headers, API))[:2] == (404, "ResourceNotFound")


async def test_host_keys_are_listed_set_and_removed_but_not_the_master_key(
    http: httpx.AsyncClient, switch: None, headers: dict[str, str]
) -> None:
    await make_site(http, headers, "app-h")
    host = f"{SITES}/app-h/host/default"
    listed = (await call(http, "POST", f"{host}/listkeys", headers, API)).json()
    assert listed["masterKey"] and "default" in listed["functionKeys"]

    made = await call(
        http, "PUT", f"{host}/functionKeys/hostkey1", headers, API, {"value": "host-value-1234"}
    )
    assert made.status_code == 201
    system = await call(
        http, "PUT", f"{host}/systemKeys/sys1", headers, API, {"value": "sys-value-1234"}
    )
    assert system.status_code == 201
    relisted = (await call(http, "POST", f"{host}/listkeys", headers, API)).json()
    assert relisted["functionKeys"]["hostkey1"] == "host-value-1234"
    assert relisted["systemKeys"]["sys1"] == "sys-value-1234"

    master = await call(
        http, "PUT", f"{host}/masterKey/_master", headers, API, {"value": "x-value-1234"}
    )
    assert problem(master) == (
        400,
        "InvalidRequestContent",
        "The master key cannot be changed here.",
    )
    unknown = await call(http, "PUT", f"{host}/other/x", headers, API, {"value": "x-value-1234"})
    assert problem(unknown) == (
        400,
        "InvalidRequestContent",
        "The key type is not one this machine keeps.",
    )

    removed = await call(http, "DELETE", f"{host}/functionKeys/hostkey1", headers, API)
    assert removed.status_code == 204
    assert problem(await call(http, "DELETE", f"{host}/functionKeys/hostkey1", headers, API))[
        :2
    ] == (
        404,
        "ResourceNotFound",
    )
    sync = await call(http, "POST", f"{host}/sync", headers, API)
    assert problem(sync)[:2] == (409, "OperationNotSupported")


def test_a_path_that_is_not_a_function_app_address_is_an_invalid_address() -> None:
    with pytest.raises(Refused) as error:
        functions.route("/subscriptions/x/providers/Microsoft.Network/dnsZones", "GET")
    assert error.value.code == "InvalidUri"
