"""Azure Application Gateways: the calls, every refusal, the start and stop, and the listener rules
the proxy is given. No Azure account is called."""

import os
from collections.abc import Mapping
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
PORT = int(os.environ["NETWORK_PROXY_PORT"])


def _props(**changes: object) -> dict[str, Any]:
    """A gateway that is valid as it stands: one listener, one pool, one rule."""
    props: dict[str, Any] = {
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
    props.update(changes)
    return props


def _gateway(props: Mapping[str, object] | None = None) -> dict[str, object]:
    return {"location": "local", "properties": props if props is not None else _props()}


@pytest.fixture(autouse=True)
def appgw(monkeypatch: pytest.MonkeyPatch) -> None:
    """Backends are http, which push's address rule allows only with CLOUD_PUSH_LOCAL. It is set
    before the app is built, which this autouse fixture makes sure of."""
    switch(monkeypatch, "NETWORK_BALANCERS_ENABLED", CLOUD_PUSH_LOCAL="true")


async def _put(
    http: httpx.AsyncClient, headers: dict[str, str], name: str, body: object
) -> httpx.Response:
    return await call(http, "PUT", f"{PATH}/{name}", headers, NETWORK, body=body)


async def test_a_gateway_is_made_read_and_deleted(
    http: httpx.AsyncClient, headers: dict[str, str], appgw: None
) -> None:
    made = await _put(http, headers, "front", _gateway())
    assert made.status_code == 201, made.text
    assert made.json()["properties"]["operationalState"] == "Running"
    got = await call(http, "GET", f"{PATH}/front", headers, NETWORK)
    assert got.json()["properties"]["sku"]["tier"] == "Standard_v2"
    listed = await call(
        http, "GET", f"{BASE}/Microsoft.Network/applicationGateways", headers, NETWORK
    )
    assert [item["name"] for item in listed.json()["value"]] == ["front"]
    gone = await call(http, "DELETE", f"{PATH}/front", headers, NETWORK)
    assert gone.status_code == 200
    assert (await call(http, "GET", f"{PATH}/front", headers, NETWORK)).status_code == 404


async def test_a_patch_changes_the_tags_only(
    http: httpx.AsyncClient, headers: dict[str, str], appgw: None
) -> None:
    await _put(http, headers, "front", _gateway())
    tagged = await call(
        http, "PATCH", f"{PATH}/front", headers, NETWORK, body={"tags": {"team": "web"}}
    )
    assert tagged.json()["tags"] == {"team": "web"}
    changed = await call(http, "PATCH", f"{PATH}/front", headers, NETWORK, body={"properties": {}})
    assert error_code(changed) == "NotSupported"


async def test_a_gateway_is_put_again_and_takes_the_default_sku(
    http: httpx.AsyncClient, headers: dict[str, str], appgw: None
) -> None:
    await _put(http, headers, "front", _gateway())
    changed = await _put(http, headers, "front", _gateway())
    assert changed.status_code == 200
    bare = {k: v for k, v in _props().items() if k != "sku"}
    defaulted = await _put(http, headers, "front", _gateway(bare))
    assert defaulted.status_code == 200, defaulted.text
    assert defaulted.json()["properties"]["sku"] == {
        "name": "Standard_v2",
        "tier": "Standard_v2",
        "capacity": 1,
    }


async def test_a_gateway_with_no_listener_takes_no_host_name(
    http: httpx.AsyncClient, headers: dict[str, str], appgw: None
) -> None:
    bare = _props(httpListeners=[], requestRoutingRules=[])
    assert (await _put(http, headers, "front", _gateway(bare))).status_code == 201


async def test_the_gateway_calls_this_server_does_not_run_are_not_found(
    http: httpx.AsyncClient, headers: dict[str, str], appgw: None
) -> None:
    await _put(http, headers, "front", _gateway())
    listed = await call(
        http,
        "GET",
        f"/subscriptions/{SUB}/providers/Microsoft.Network/applicationGateways",
        headers,
        NETWORK,
    )
    assert [item["name"] for item in listed.json()["value"]] == ["front"]
    no_sub = await http.get(
        "/providers/Microsoft.Network/applicationGateways",
        params={"api-version": NETWORK},
        headers=headers,
    )
    assert no_sub.status_code == 404
    put_list = await call(http, "PUT", PATH, headers, NETWORK, body=_gateway())
    assert put_list.status_code == 404
    posted = await call(http, "POST", f"{PATH}/front", headers, NETWORK)
    assert posted.status_code == 404


async def test_start_and_stop_change_the_state_and_the_routes(
    http: httpx.AsyncClient, headers: dict[str, str], appgw: None, cloud: FastAPI
) -> None:
    await _put(http, headers, "front", _gateway())
    stopped = await call(http, "POST", f"{PATH}/front/stop", headers, NETWORK)
    assert stopped.json()["properties"]["operationalState"] == "Stopped"
    async with cloud.state.sessions.begin() as session:
        assert await azure_routes.listeners(session) == {}
    started = await call(http, "POST", f"{PATH}/front/start", headers, NETWORK)
    assert started.json()["properties"]["operationalState"] == "Running"


@pytest.mark.parametrize(
    ("props", "code"),
    [
        ({"frontendPorts": [{"name": "port", "properties": {"port": 80}}]}, "NotSupported"),
        (
            {
                "frontendIPConfigurations": [
                    {"name": "front", "properties": {"publicIPAddress": {"id": "x"}}}
                ]
            },
            "NotSupported",
        ),
        (
            {
                "frontendIPConfigurations": [
                    {"name": "front", "properties": {"subnet": {"id": "x"}}}
                ]
            },
            "NotSupported",
        ),
        (
            {
                "frontendIPConfigurations": [
                    {"name": "front", "properties": {"privateIPAddress": "10.0.0.4"}}
                ]
            },
            "NotSupported",
        ),
        ({"probes": [{"name": "p"}]}, "NotSupported"),
        ({"urlPathMaps": [{"name": "m"}]}, "NotSupported"),
        ({"gatewayIPConfigurations": [{"name": "g"}]}, "NotSupported"),
        ({"sslCertificates": [{"name": "c"}]}, "NotSupported"),
        ({"webApplicationFirewallConfiguration": {"enabled": True}}, "NotSupported"),
        ({"madeUp": 1}, "NotSupported"),
        ({"sku": {"name": "WAF_v2", "tier": "WAF_v2"}}, "NotSupported"),
        ({"sku": {"name": "Standard_v2", "tier": "Standard_v2", "capacity": 2}}, "NotSupported"),
    ],
)
async def test_a_gateway_refuses_what_this_server_does_not_run(
    http: httpx.AsyncClient,
    headers: dict[str, str],
    appgw: None,
    props: dict[str, object],
    code: str,
) -> None:
    response = await _put(http, headers, "bad", _gateway(_props() | props))
    assert response.status_code == 400, response.text
    assert error_code(response) == code


async def test_a_listener_and_rule_are_checked(
    http: httpx.AsyncClient, headers: dict[str, str], appgw: None
) -> None:
    no_host = _props()
    no_host["httpListeners"][0]["properties"].pop("hostName")
    assert error_code(await _put(http, headers, "a", _gateway(no_host))) == "InvalidRequestContent"
    https = _props()
    https["httpListeners"][0]["properties"]["protocol"] = "Https"
    assert error_code(await _put(http, headers, "b", _gateway(https))) == "NotSupported"
    dangling = _props()
    dangling["requestRoutingRules"][0]["properties"]["httpListener"] = {"id": "x/nope"}
    assert error_code(await _put(http, headers, "c", _gateway(dangling))) == "InvalidRequestContent"
    path_rule = _props()
    path_rule["requestRoutingRules"][0]["properties"]["ruleType"] = "PathBasedRouting"
    assert error_code(await _put(http, headers, "d", _gateway(path_rule))) == "NotSupported"
    unknown_pool = _props()
    unknown_pool["requestRoutingRules"][0]["properties"]["backendAddressPool"] = {"id": "x/none"}
    assert (
        error_code(await _put(http, headers, "e", _gateway(unknown_pool)))
        == "InvalidRequestContent"
    )


async def test_a_private_backend_address_is_allowed_only_with_the_local_rule(
    http: httpx.AsyncClient, headers: dict[str, str], appgw: None
) -> None:
    """With CLOUD_PUSH_LOCAL on, push's rule lets a private address through, as for pushes."""
    private = _props(
        backendAddressPools=[
            {"name": "pool", "properties": {"backendAddresses": [{"ipAddress": "10.0.0.9"}]}}
        ]
    )
    made = await _put(http, headers, "p", _gateway(private))
    assert made.status_code == 201, made.text


async def test_a_host_name_is_answered_by_one_gateway_only(
    http: httpx.AsyncClient, headers: dict[str, str], appgw: None
) -> None:
    assert (await _put(http, headers, "one", _gateway())).status_code == 201
    taken = await _put(http, headers, "two", _gateway())
    assert taken.status_code == 409
    assert error_code(taken) == "Conflict"


async def test_the_listener_rules_the_proxy_gets_are_built_from_the_gateway(
    http: httpx.AsyncClient, headers: dict[str, str], appgw: None, cloud: FastAPI
) -> None:
    await _put(http, headers, "front", _gateway())
    async with cloud.state.sessions.begin() as session:
        listeners = await azure_routes.listeners(session)
    key = f"web.example.com:{PORT}"
    assert set(listeners) == {key}
    (rule,) = listeners[key]
    assert isinstance(rule.action, proxy.Forward)
    assert rule.action.targets == ("http://backend.example.com:8080",)
    assert rule.action.append is True


async def test_the_limit_and_the_subscription_scope_are_checked(
    http: httpx.AsyncClient, headers: dict[str, str], appgw: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("NETWORK_AZURE_GATEWAY_LIMIT", "1")
    from app.cloud.network.settings_azure import azure_network_settings

    azure_network_settings.cache_clear()
    assert (await _put(http, headers, "one", _gateway())).status_code == 201
    other = _props(
        httpListeners=[
            {
                "name": "listen",
                "properties": {
                    "frontendIPConfiguration": {"id": "x/frontendIPConfigurations/front"},
                    "frontendPort": {"id": "x/frontendPorts/port"},
                    "protocol": "Http",
                    "hostName": "other.example.com",
                },
            }
        ]
    )
    full = await _put(http, headers, "two", _gateway(other))
    assert error_code(full) == "QuotaExceeded"
    bad_name = await call(
        http, "GET", f"{BASE}/Microsoft.Network/applicationGateways/-x", headers, NETWORK
    )
    assert error_code(bad_name) == "InvalidResourceName"


async def test_a_gateway_can_be_read_only_with_a_matching_name(
    http: httpx.AsyncClient, headers: dict[str, str], appgw: None
) -> None:
    missing = await call(http, "GET", f"{PATH}/nothing", headers, NETWORK)
    assert missing.status_code == 404
    other_group = await call(
        http,
        "GET",
        f"/subscriptions/{SUB}/resourceGroups/other/providers/Microsoft.Network/applicationGateways/front",
        headers,
        NETWORK,
    )
    assert other_group.status_code == 404
