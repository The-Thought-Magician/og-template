"""The shared Azure Resource Manager rules of the network part: the path, the api-version, the
scope, the switches, the token, the conditional headers, paging and the error shape. Each refusal
has a test. No Azure account is called."""

import json
from urllib.parse import urlsplit

import httpx
import pytest
from fastapi import FastAPI

from app.cloud.call import Refused
from app.cloud.network import azure
from app.cloud.network import azure_arm as arm
from app.config import Settings

from .network_azure_support import (  # noqa: F401 (the fixtures are used by name)
    BASE,
    DNS,
    GROUP,
    NETWORK,
    SUB,
    bearer,
    call,
    creds,
    error_code,
    headers,
    http,
    make_key,
    reset_settings,
    switch,
    zone_path,
)


def test_parse_reads_scope_and_provider() -> None:
    route = arm.parse(f"{BASE}/Microsoft.Network/dnsZones/example.com/A/www")
    assert route is not None
    assert route.group == GROUP and route.subscription == SUB
    assert route.namespace == "microsoft.network"
    assert route.kind == "dnszones"
    assert route.rest == ("dnsZones", "example.com", "A", "www")


def test_parse_reads_subscription_level_and_tenant_level() -> None:
    sub_level = arm.parse(f"/subscriptions/{SUB}/providers/Microsoft.Network/dnszones")
    assert sub_level is not None and sub_level.group is None
    tenant = arm.parse("/providers/Microsoft.CertificateRegistration/operations")
    assert tenant is not None and tenant.subscription is None
    assert tenant.rest == ("operations",)


def test_parse_refuses_a_path_without_a_provider() -> None:
    assert arm.parse("/subscriptions/x") is None
    assert arm.parse("/subscriptions/x/resourceGroups/y") is None


def test_check_scope_refuses_a_bad_subscription_and_group() -> None:
    with pytest.raises(Refused) as bad_sub:
        arm.check_scope(arm.Route("not-a-guid", None, "microsoft.network", ()))
    assert bad_sub.value.code == "InvalidSubscriptionId"
    with pytest.raises(Refused) as bad_group:
        arm.check_scope(arm.Route(SUB, "bad.", "microsoft.network", ()))
    assert bad_group.value.code == "InvalidResourceGroupName"
    arm.check_scope(arm.Route(SUB, "rg.ok", "microsoft.network", ()))


def test_check_version_refuses_missing_and_unknown() -> None:
    with pytest.raises(Refused) as missing:
        arm.check_version({}, frozenset({DNS}))
    assert missing.value.code == "MissingApiVersionParameter"
    with pytest.raises(Refused) as unknown:
        arm.check_version({"api-version": "1999-01-01"}, frozenset({DNS}))
    assert unknown.value.code == "InvalidApiVersionParameter"
    arm.check_version({"api-version": DNS}, frozenset({DNS}))


def test_number_refuses_out_of_range_and_uses_the_default() -> None:
    assert arm.number({}, "$top", 1, 10, 5) == 5
    assert arm.number({"$top": "3"}, "$top", 1, 10, 5) == 3
    for bad in ("0", "11", "x"):
        with pytest.raises(Refused):
            arm.number({"$top": bad}, "$top", 1, 10, 5)


def test_condition_refuses_a_changed_or_existing_resource() -> None:
    arm.condition({}, None)
    arm.condition({"if-match": "*"}, "abc")
    arm.condition({"if-match": '"abc"'}, "abc")
    arm.condition({"if-none-match": "*"}, None)
    with pytest.raises(Refused) as stale:
        arm.condition({"if-match": "zzz"}, "abc")
    assert stale.value.status == 412
    with pytest.raises(Refused) as exists:
        arm.condition({"if-none-match": "*"}, "abc")
    assert exists.value.status == 412


def test_in_scope_and_list_scope() -> None:
    route = arm.Route(SUB, GROUP, "microsoft.network", ())
    assert arm.in_scope(SUB.upper(), GROUP.upper(), route)
    assert not arm.in_scope("other", GROUP, route)
    assert not arm.in_scope(SUB, "other", route)
    assert arm.in_scope("anything", "anything", arm.Route(None, None, "microsoft.network", ()))
    assert arm.list_scope(route) == (SUB.lower(), GROUP.lower())


def test_refuse_if_sent_passes_empty_values() -> None:
    arm.refuse_if_sent({"a": [], "b": None, "c": {}}, ["a", "b", "c"], "Thing")
    with pytest.raises(Refused) as sent:
        arm.refuse_if_sent({"a": [1]}, ["a"], "Thing")
    assert sent.value.code == "NotSupported"


def test_render_is_the_arm_error_shape() -> None:
    response = arm.render(Refused("Code1", "A sentence.", 409), "rid-1")
    assert response.status_code == 409
    assert response.headers["x-ms-request-id"] == "rid-1"
    assert json.loads(bytes(response.body)) == {
        "error": {"code": "Code1", "message": "A sentence."}
    }


async def test_no_token_is_refused_with_arm_shape(http: httpx.AsyncClient) -> None:
    response = await call(http, "GET", f"{BASE}/Microsoft.Network/dnsZones", {}, DNS)
    assert response.status_code == 401
    assert error_code(response) == "AuthenticationFailed"


async def test_a_token_for_another_resource_is_refused(
    http: httpx.AsyncClient, cloud: FastAPI, cloud_settings: Settings
) -> None:
    creds = await make_key(cloud, cloud_settings, "")
    vault = await http.post(
        f"/{creds['AZURE_TENANT_ID']}/oauth2/v2.0/token",
        data={
            "grant_type": "client_credentials",
            "client_id": creds["AZURE_CLIENT_ID"],
            "client_secret": creds["AZURE_CLIENT_SECRET"],
            "scope": "https://vault.azure.net/.default",
        },
    )
    token = {"authorization": f"Bearer {vault.json()['access_token']}"}
    response = await call(http, "GET", f"{BASE}/Microsoft.Network/dnsZones", token, DNS)
    assert response.status_code == 401


async def test_the_switch_off_is_refused(
    http: httpx.AsyncClient, headers: dict[str, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    switch(monkeypatch)
    response = await call(http, "GET", f"{BASE}/Microsoft.Network/dnsZones", headers, DNS)
    assert response.status_code == 403
    assert error_code(response) == "ServiceDisabled"


def test_unknown_namespace_is_not_claimed() -> None:
    """A namespace this part does not run is another part's call, so this part does not claim it."""
    foo = f"/subscriptions/{SUB}/providers/Microsoft.Foo/bar"
    assert not azure.matches(foo, f"api-version={DNS}", {})


async def test_a_bad_body_is_refused(
    http: httpx.AsyncClient, headers: dict[str, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    switch(monkeypatch, "NETWORK_DNS_ENABLED")
    path = zone_path("example.com")
    not_json = await http.put(path, params={"api-version": DNS}, headers=headers, content="nope")
    assert error_code(not_json) == "InvalidRequestContent"
    as_list = await call(http, "PUT", path, headers, DNS, body=[1])
    assert error_code(as_list) == "InvalidRequestContent"
    unknown = await call(http, "PUT", path, headers, DNS, body={"identity": {"type": "x"}})
    assert unknown.status_code == 400
    assert error_code(unknown) == "NotSupported"
    switch(monkeypatch, "NETWORK_DNS_ENABLED", "NETWORK_BALANCERS_ENABLED")
    gateway = f"{BASE}/Microsoft.Network/applicationGateways/web"
    as_text = await call(
        http, "PUT", gateway, headers, NETWORK, body={"location": "local", "properties": "x"}
    )
    assert error_code(as_text) == "InvalidRequestContent"


async def test_a_name_the_key_may_not_use_is_refused(
    http: httpx.AsyncClient,
    cloud: FastAPI,
    cloud_settings: Settings,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    switch(monkeypatch, "NETWORK_DNS_ENABLED")
    creds = await make_key(cloud, cloud_settings, "app-")
    limited = await bearer(http, creds)
    response = await call(
        http, "PUT", zone_path("other.example.com"), limited, DNS, body={"location": "local"}
    )
    assert response.status_code == 403
    assert error_code(response) == "AuthorizationFailed"


async def test_a_wrong_location_is_refused(
    http: httpx.AsyncClient, headers: dict[str, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    switch(monkeypatch, "NETWORK_DNS_ENABLED")
    response = await call(
        http, "PUT", zone_path("example.com"), headers, DNS, body={"location": "westus"}
    )
    assert response.status_code == 400
    assert error_code(response) == "LocationNotAvailableForResourceType"


async def test_paging_gives_a_next_link(
    http: httpx.AsyncClient, headers: dict[str, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    switch(monkeypatch, "NETWORK_DNS_ENABLED")
    for name in ("one.example.com", "two.example.com", "three.example.com"):
        made = await call(http, "PUT", zone_path(name), headers, DNS, body={"location": "local"})
        assert made.status_code == 201, made.text
    first = await call(
        http, "GET", f"{BASE}/Microsoft.Network/dnsZones", headers, DNS, extra={"$top": "2"}
    )
    assert len(first.json()["value"]) == 2
    link = first.json()["nextLink"]
    assert "%24skiptoken=2" in link or "$skiptoken=2" in link
    parts = urlsplit(link)
    second = await http.get(f"{parts.path}?{parts.query}", headers=headers)
    assert second.status_code == 200, second.text
    assert len(second.json()["value"]) == 1
    assert "nextLink" not in second.json()


async def test_a_conflicting_etag_is_refused(
    http: httpx.AsyncClient, headers: dict[str, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    switch(monkeypatch, "NETWORK_DNS_ENABLED")
    path = zone_path("example.com")
    made = await call(http, "PUT", path, headers, DNS, body={"location": "local"})
    assert made.status_code == 201
    again = await call(
        http,
        "PUT",
        path,
        headers | {"if-none-match": "*"},
        DNS,
        body={"location": "local"},
    )
    assert again.status_code == 412
    stale = await call(http, "DELETE", path, headers | {"if-match": "not-the-etag"}, DNS)
    assert stale.status_code == 412
