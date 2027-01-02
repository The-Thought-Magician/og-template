"""Azure Application Gateways over the HTTP door, against the database: gateways made, read, listed,
started, stopped, changed and deleted; each refusal of a gateway body, of its host name, of its
state calls and of its etag; the limit; and the listeners the proxy gets from the running ones.
No Azure account is called."""

from typing import Any

import httpx
import pytest
from fastapi import FastAPI

from app.cloud.network import azure_routes, proxy
from app.cloud.network.settings_amazon import network_settings

from .network_azure_support import (  # noqa: F401 (the fixtures are used by name)
    BASE,
    NETWORK,
    SUB,
    call,
    creds,
    error_code,
    headers,
    http,
    reset_settings,
    switch,
)

PATH = f"{BASE}/Microsoft.Network/applicationGateways"
OTHER = (
    f"/subscriptions/{SUB}/resourceGroups/rg-other/providers/Microsoft.Network/applicationGateways"
)


def _props() -> dict[str, Any]:
    """A gateway that is valid as it stands: one listener, one pool and one rule."""
    return {
        "sku": {"name": "Standard_v2", "tier": "Standard_v2", "capacity": 1},
        "frontendIPConfigurations": [
            {"name": "front", "properties": {"privateIPAddress": "127.0.0.1"}}
        ],
        "frontendPorts": [
            {"name": "port", "properties": {"port": network_settings().network_proxy_port}}
        ],
        "backendAddressPools": [
            {"name": "pool", "properties": {"backendAddresses": [{"fqdn": "backend.example.com"}]}}
        ],
        "backendHttpSettingsCollection": [
            {
                "name": "http",
                "properties": {"port": 8080, "protocol": "Http", "cookieBasedAffinity": "Disabled"},
            }
        ],
        "httpListeners": [
            {
                "name": "listen",
                "properties": {
                    "frontendIPConfiguration": {"id": f"{PATH}/x/frontendIPConfigurations/front"},
                    "frontendPort": {"id": f"{PATH}/x/frontendPorts/port"},
                    "protocol": "Http",
                    "hostName": "web.example.com",
                },
            }
        ],
        "requestRoutingRules": [
            {
                "name": "rule",
                "properties": {
                    "ruleType": "Basic",
                    "httpListener": {"id": f"{PATH}/x/httpListeners/listen"},
                    "backendAddressPool": {"id": f"{PATH}/x/backendAddressPools/pool"},
                    "backendHttpSettings": {"id": f"{PATH}/x/backendHttpSettingsCollection/http"},
                },
            }
        ],
    }


def _other_rule() -> dict[str, Any]:
    """A second rule that names the listener of the first, so two rules share one listener."""
    return {"name": "second", "properties": dict(_props()["requestRoutingRules"][0]["properties"])}


# Each change to a valid gateway, with the code it is refused with.
CASES: list[tuple[Any, str]] = [
    (lambda p: p["sku"].update(name="Basic"), "NotSupported"),
    (lambda p: p["sku"].update(capacity=2), "NotSupported"),
    (lambda p: p["sku"].update(tier="Standard"), "NotSupported"),
    (lambda p: p.update(sku="Standard_v2"), "InvalidRequestContent"),
    (lambda p: p.update(zones=["1"]), "NotSupported"),
    (lambda p: p.update(probes=[{}]), "NotSupported"),
    (lambda p: p.update(foo={"x": 1}), "NotSupported"),
    (
        lambda p: p["frontendIPConfigurations"][0].update(
            properties={"publicIPAddress": {"id": "x"}}
        ),
        "NotSupported",
    ),
    (
        lambda p: p["frontendIPConfigurations"][0].update(properties={"subnet": {"id": "x"}}),
        "NotSupported",
    ),
    (
        lambda p: p["frontendIPConfigurations"][0]["properties"].update(
            privateIPAddress="10.0.0.5"
        ),
        "NotSupported",
    ),
    (lambda p: p["frontendIPConfigurations"][0].update(properties=["x"]), "InvalidRequestContent"),
    (lambda p: p["frontendPorts"][0]["properties"].update(port=80), "NotSupported"),
    (lambda p: p.update(frontendPorts={"name": "port"}), "InvalidRequestContent"),
    (lambda p: p.update(frontendPorts=["port"]), "InvalidRequestContent"),
    (
        lambda p: p["backendAddressPools"][0]["properties"].update(backendAddresses=[{}]),
        "InvalidRequestContent",
    ),
    (
        lambda p: p["backendAddressPools"][0]["properties"].update(
            backendAddresses=[{"fqdn": "user@backend.example.com"}]
        ),
        "InvalidRequestContent",
    ),
    (
        lambda p: p["backendAddressPools"][0]["properties"].update(
            backendAddresses=[{"ipAddress": "127.0.0.1:80"}]
        ),
        "InvalidRequestContent",
    ),
    (
        lambda p: p["backendHttpSettingsCollection"][0]["properties"].update(port=0),
        "InvalidRequestContent",
    ),
    (
        lambda p: p["backendHttpSettingsCollection"][0]["properties"].update(port="80"),
        "InvalidRequestContent",
    ),
    (
        lambda p: p["backendHttpSettingsCollection"][0]["properties"].update(protocol="Https"),
        "NotSupported",
    ),
    (
        lambda p: p["backendHttpSettingsCollection"][0]["properties"].update(
            cookieBasedAffinity="Enabled"
        ),
        "NotSupported",
    ),
    (
        lambda p: p["backendHttpSettingsCollection"][0]["properties"].update(probe={"id": "x"}),
        "NotSupported",
    ),
    (
        lambda p: p["backendHttpSettingsCollection"][0]["properties"].update(
            pickHostNameFromBackendAddress=True
        ),
        "NotSupported",
    ),
    (lambda p: p["httpListeners"][0]["properties"].update(protocol="Https"), "NotSupported"),
    (lambda p: p["httpListeners"][0]["properties"].pop("hostName"), "InvalidRequestContent"),
    (
        lambda p: p["httpListeners"][0]["properties"].update(sslCertificate={"id": "x"}),
        "NotSupported",
    ),
    (
        lambda p: p["httpListeners"][0]["properties"].update(
            frontendIPConfiguration={"id": f"{PATH}/x/frontendIPConfigurations/nope"}
        ),
        "InvalidRequestContent",
    ),
    (
        lambda p: p["httpListeners"][0]["properties"].update(
            frontendPort={"id": f"{PATH}/x/frontendPorts/nope"}
        ),
        "InvalidRequestContent",
    ),
    (
        lambda p: p["requestRoutingRules"][0]["properties"].update(ruleType="PathBasedRouting"),
        "NotSupported",
    ),
    (
        lambda p: p["requestRoutingRules"][0]["properties"].update(priority=1),
        "NotSupported",
    ),
    (
        lambda p: p["requestRoutingRules"][0]["properties"].update(
            httpListener={"id": f"{PATH}/x/httpListeners/nope"}
        ),
        "InvalidRequestContent",
    ),
    (lambda p: p["requestRoutingRules"].append(_other_rule()), "InvalidRequestContent"),
    (
        lambda p: p["backendAddressPools"].append({"name": "POOL", "properties": {}}),
        "InvalidRequestContent",
    ),
    (lambda p: p["backendAddressPools"].append({"properties": {}}), "InvalidRequestContent"),
    (
        lambda p: p["requestRoutingRules"][0]["properties"].pop("backendHttpSettings"),
        "InvalidRequestContent",
    ),
    (
        lambda p: p["requestRoutingRules"][0]["properties"].update(httpListener="nope"),
        "InvalidRequestContent",
    ),
]


@pytest.fixture(autouse=True)
def appgw(monkeypatch: pytest.MonkeyPatch) -> None:
    """Backends are http, which the address rule allows only with CLOUD_PUSH_LOCAL. It is set
    before the app is built, which this autouse fixture makes sure of."""
    switch(monkeypatch, "NETWORK_BALANCERS_ENABLED", CLOUD_PUSH_LOCAL="true")


async def _put(
    http: httpx.AsyncClient,
    headers: dict[str, str],
    name: str,
    props: dict[str, Any],
    path: str | None = None,
) -> httpx.Response:
    body = {"location": "local", "properties": props}
    return await call(http, "PUT", path or f"{PATH}/{name}", headers, NETWORK, body=body)


async def test_a_gateway_is_made_read_listed_stopped_started_changed_and_deleted(
    http: httpx.AsyncClient, headers: dict[str, str], appgw: None
) -> None:
    made = await _put(http, headers, "web", _props())
    assert made.status_code == 201
    assert made.json()["properties"]["operationalState"] == "Running"
    assert (await call(http, "GET", f"{PATH}/web", headers, NETWORK)).status_code == 200
    listed = await call(http, "GET", PATH, headers, NETWORK)
    assert [item["name"] for item in listed.json()["value"]] == ["web"]
    stopped = await call(http, "POST", f"{PATH}/web/stop", headers, NETWORK)
    assert stopped.status_code == 200
    assert stopped.json()["properties"]["operationalState"] == "Stopped"
    started = await call(http, "POST", f"{PATH}/web/start", headers, NETWORK)
    assert started.json()["properties"]["operationalState"] == "Running"
    tagged = await call(
        http, "PATCH", f"{PATH}/web", headers, NETWORK, body={"tags": {"team": "web"}}
    )
    assert tagged.json()["tags"] == {"team": "web"}
    gone = await call(http, "DELETE", f"{PATH}/web", headers, NETWORK)
    assert gone.status_code == 200
    assert (await call(http, "GET", f"{PATH}/web", headers, NETWORK)).status_code == 404


async def test_a_running_gateway_is_a_listener_and_a_stopped_one_is_not(
    http: httpx.AsyncClient, headers: dict[str, str], cloud: FastAPI, appgw: None
) -> None:
    assert (await _put(http, headers, "web", _props())).status_code == 201
    key = f"web.example.com:{network_settings().network_proxy_port}"
    async with cloud.state.sessions.begin() as session:
        found = await azure_routes.listeners(session)
    assert list(found) == [key]
    (rule,) = found[key]
    assert isinstance(rule.action, proxy.Forward)
    assert rule.action.targets == ("http://backend.example.com:8080",)
    await call(http, "POST", f"{PATH}/web/stop", headers, NETWORK)
    async with cloud.state.sessions.begin() as session:
        assert await azure_routes.listeners(session) == {}


async def test_a_running_gateway_with_a_pool_with_no_address_is_no_listener(
    http: httpx.AsyncClient, headers: dict[str, str], cloud: FastAPI, appgw: None
) -> None:
    props = _props()
    props["backendAddressPools"] = [{"name": "pool"}]
    assert (await _put(http, headers, "web", props)).status_code == 201
    async with cloud.state.sessions.begin() as session:
        assert await azure_routes.listeners(session) == {}


async def test_a_gateway_in_another_group_is_not_seen_and_cannot_be_taken(
    http: httpx.AsyncClient, headers: dict[str, str], appgw: None
) -> None:
    assert (await _put(http, headers, "web", _props())).status_code == 201
    taken = await _put(http, headers, "web", _props(), path=f"{OTHER}/web")
    assert taken.status_code == 409
    assert error_code(taken) == "Conflict"
    assert (await call(http, "GET", f"{OTHER}/web", headers, NETWORK)).status_code == 404
    assert (await call(http, "POST", f"{OTHER}/web/stop", headers, NETWORK)).status_code == 404
    assert (await call(http, "DELETE", f"{OTHER}/web", headers, NETWORK)).status_code == 404
    listed = await call(http, "GET", OTHER, headers, NETWORK)
    assert listed.json()["value"] == []
    no_group = await _put(
        http,
        headers,
        "api",
        _props(),
        path=f"/subscriptions/{SUB}/providers/Microsoft.Network/applicationGateways/api",
    )
    assert no_group.status_code == 404


@pytest.mark.parametrize(("change", "code"), CASES)
async def test_a_gateway_body_the_server_cannot_run_is_refused(
    http: httpx.AsyncClient,
    headers: dict[str, str],
    appgw: None,
    change: Any,
    code: str,
) -> None:
    props = _props()
    change(props)
    response = await _put(http, headers, "web", props)
    assert response.status_code == 400, code
    assert error_code(response) == code
    assert (await call(http, "GET", f"{PATH}/web", headers, NETWORK)).status_code == 404


async def test_a_host_name_is_answered_by_one_gateway_only(
    http: httpx.AsyncClient, headers: dict[str, str], appgw: None
) -> None:
    assert (await _put(http, headers, "web", _props())).status_code == 201
    taken = await _put(http, headers, "api", _props())
    assert taken.status_code == 409
    assert error_code(taken) == "Conflict"
    other = _props()
    other["httpListeners"][0]["properties"]["hostName"] = "api.example.com"
    assert (await _put(http, headers, "api", other)).status_code == 201


async def test_the_gateway_limit_is_checked(
    http: httpx.AsyncClient, headers: dict[str, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    switch(monkeypatch, "NETWORK_BALANCERS_ENABLED", NETWORK_AZURE_GATEWAY_LIMIT="1")
    assert (await _put(http, headers, "web", _props())).status_code == 201
    other = _props()
    other["httpListeners"][0]["properties"]["hostName"] = "api.example.com"
    full = await _put(http, headers, "api", other)
    assert full.status_code == 409
    assert error_code(full) == "QuotaExceeded"


async def test_a_gateway_patch_changes_only_its_tags(
    http: httpx.AsyncClient, headers: dict[str, str], appgw: None
) -> None:
    assert (await _put(http, headers, "web", _props())).status_code == 201
    props = await call(http, "PATCH", f"{PATH}/web", headers, NETWORK, body={"properties": {}})
    assert props.status_code == 400
    assert error_code(props) == "NotSupported"
    moved = await call(
        http, "PATCH", f"{PATH}/web", headers, NETWORK, body={"location": "westeurope"}
    )
    assert error_code(moved) == "NotSupported"
    bad_tags = await call(http, "PATCH", f"{PATH}/web", headers, NETWORK, body={"tags": ["team"]})
    assert error_code(bad_tags) == "InvalidRequestContent"
    stale = await call(
        http, "PATCH", f"{PATH}/web", headers | {"if-match": "old"}, NETWORK, body={"tags": {}}
    )
    assert stale.status_code == 412


async def test_a_state_call_that_is_not_known_is_refused(
    http: httpx.AsyncClient, headers: dict[str, str], appgw: None
) -> None:
    assert (await _put(http, headers, "web", _props())).status_code == 201
    restart = await call(http, "POST", f"{PATH}/web/restart", headers, NETWORK)
    assert restart.status_code == 400
    assert error_code(restart) == "NotSupported"
    read = await call(http, "GET", f"{PATH}/web/stop", headers, NETWORK)
    assert error_code(read) == "NotSupported"
    put = await call(http, "PUT", f"{PATH}/web/start", headers, NETWORK, body={})
    assert error_code(put) == "NotSupported"
    missing = await call(http, "POST", f"{PATH}/nope/stop", headers, NETWORK)
    assert missing.status_code == 404
    assert error_code(missing) == "ResourceNotFound"


async def test_a_gateway_put_and_delete_check_the_etag(
    http: httpx.AsyncClient, headers: dict[str, str], appgw: None
) -> None:
    made = await _put(http, headers, "web", _props())
    etag = made.json()["etag"]
    stale = await _put(http, headers | {"if-match": "old"}, "web", _props())
    assert stale.status_code == 412
    assert error_code(stale) == "PreconditionFailed"
    again = await _put(http, headers | {"if-none-match": "*"}, "web", _props())
    assert again.status_code == 412
    wrong = headers | {"if-match": "old"}
    gone = await call(http, "DELETE", f"{PATH}/web", wrong, NETWORK)
    assert gone.status_code == 412
    ok = await call(http, "DELETE", f"{PATH}/web", headers | {"if-match": etag}, NETWORK)
    assert ok.status_code == 200
