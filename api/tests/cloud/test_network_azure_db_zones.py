"""Azure DNS zones over the HTTP door, against the database: create, read, list, change and delete,
the group a zone belongs to, its limits, its etag, and the zone source our DNS server reads. Record
sets are in test_network_azure_db_records.py. No Azure account is called."""

from collections.abc import Mapping

import httpx
import pytest
from fastapi import FastAPI

from app.cloud.network import azure_dns
from app.config import Settings

from .network_azure_support import (  # noqa: F401 (the fixtures are used by name)
    BASE,
    DNS,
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

LOCAL = {"location": "local"}
LIST = f"{BASE}/Microsoft.Network/dnsZones"
OTHER = f"/subscriptions/{SUB}/resourceGroups/rg-other/providers/Microsoft.Network/dnsZones"


@pytest.fixture
def dns(monkeypatch: pytest.MonkeyPatch) -> None:
    switch(monkeypatch, "NETWORK_DNS_ENABLED")


async def _made(
    http: httpx.AsyncClient,
    headers: dict[str, str],
    name: str = "example.com",
    body: Mapping[str, object] = LOCAL,
) -> httpx.Response:
    return await call(http, "PUT", zone_path(name), headers, DNS, body=body)


async def test_a_zone_is_made_with_its_apex_sets_changed_and_deleted(
    http: httpx.AsyncClient, headers: dict[str, str], dns: None
) -> None:
    made = await _made(http, headers, body=LOCAL | {"tags": {"a": "b"}})
    assert made.status_code == 201
    assert made.json()["properties"]["numberOfRecordSets"] == 2
    assert made.json()["properties"]["nameServers"] == ["ns1.local.", "ns2.local."]
    for kind in ("SOA", "NS"):
        apex = await call(http, "GET", zone_path("example.com", kind, "@"), headers, DNS)
        assert apex.status_code == 200, kind
    again = await _made(http, headers)
    assert again.status_code == 200
    assert again.json()["tags"] == {}
    patched = await call(
        http, "PATCH", zone_path("example.com"), headers, DNS, body={"tags": {"x": "y"}}
    )
    assert patched.json()["tags"] == {"x": "y"}
    gone = await call(http, "DELETE", zone_path("example.com"), headers, DNS)
    assert gone.status_code == 200
    missing = await call(http, "GET", zone_path("example.com"), headers, DNS)
    assert missing.status_code == 404
    assert error_code(missing) == "ResourceNotFound"


async def test_zones_are_listed_by_group_and_by_subscription_and_a_list_pages(
    http: httpx.AsyncClient, headers: dict[str, str], dns: None
) -> None:
    for name in ("a.example.com", "b.example.com", "c.example.com"):
        assert (await _made(http, headers, name)).status_code == 201
    in_group = await call(http, "GET", LIST, headers, DNS)
    names = [item["name"] for item in in_group.json()["value"]]
    assert names == ["a.example.com", "b.example.com", "c.example.com"]
    everywhere = await call(
        http, "GET", f"/subscriptions/{SUB}/providers/Microsoft.Network/dnszones", headers, DNS
    )
    assert len(everywhere.json()["value"]) == 3
    paged = await call(http, "GET", LIST, headers, DNS, extra={"$top": "2"})
    assert len(paged.json()["value"]) == 2
    assert "nextLink" in paged.json()


async def test_a_zone_is_seen_and_changed_only_in_its_own_group(
    http: httpx.AsyncClient, headers: dict[str, str], dns: None
) -> None:
    assert (await _made(http, headers)).status_code == 201
    other_path = f"{OTHER}/example.com"
    seen = await call(http, "GET", other_path, headers, DNS)
    assert seen.status_code == 404
    taken = await call(http, "PUT", other_path, headers, DNS, body=LOCAL)
    assert taken.status_code == 409
    assert error_code(taken) == "Conflict"
    gone = await call(http, "DELETE", other_path, headers, DNS)
    assert gone.status_code == 404
    listed = await call(http, "GET", OTHER, headers, DNS)
    assert listed.json()["value"] == []


async def test_a_private_zone_and_virtual_networks_are_refused_on_create_and_change(
    http: httpx.AsyncClient, headers: dict[str, str], dns: None
) -> None:
    assert (await _made(http, headers)).status_code == 201
    cases = [
        ("PUT", {"properties": {"zoneType": "Private"}}),
        ("PUT", {"properties": {"registrationVirtualNetworks": [{"id": "vnet"}]}}),
        ("PATCH", {"properties": {"zoneType": "Private"}}),
        ("PATCH", {"properties": {"resolutionVirtualNetworks": [{"id": "vnet"}]}}),
    ]
    for method, body in cases:
        response = await call(http, method, zone_path("example.com"), headers, DNS, body=body)
        assert response.status_code == 400, (method, body)
        assert error_code(response) == "NotSupported"


async def test_a_zone_name_location_and_route_are_checked(
    http: httpx.AsyncClient, headers: dict[str, str], dns: None
) -> None:
    for name in ("localhost", "bad_name.example.com", "-x.example.com"):
        response = await _made(http, headers, name)
        assert response.status_code == 400, name
        assert error_code(response) == "InvalidResourceName"
    far = await _made(http, headers, body={"location": "westeurope"})
    assert far.status_code == 400
    assert error_code(far) == "LocationNotAvailableForResourceType"
    assert (await _made(http, headers)).status_code == 201
    moved = await call(
        http, "PATCH", zone_path("example.com"), headers, DNS, body={"location": "westeurope"}
    )
    assert moved.status_code == 400
    assert error_code(moved) == "LocationNotAvailableForResourceType"
    no_group = await call(
        http,
        "PUT",
        f"/subscriptions/{SUB}/providers/Microsoft.Network/dnsZones/other.example.com",
        headers,
        DNS,
        body=LOCAL,
    )
    assert no_group.status_code == 404


async def test_the_etag_of_a_zone_is_checked_before_a_change_or_a_delete(
    http: httpx.AsyncClient, headers: dict[str, str], dns: None
) -> None:
    made = await _made(http, headers)
    etag = made.json()["etag"]
    wrong = headers | {"if-match": "not-the-etag"}
    stale = await call(
        http, "PATCH", zone_path("example.com"), wrong, DNS, body={"tags": {"a": "b"}}
    )
    assert stale.status_code == 412
    assert error_code(stale) == "PreconditionFailed"
    again = await _made(http, headers | {"if-none-match": "*"})
    assert again.status_code == 412
    gone = await call(http, "DELETE", zone_path("example.com"), wrong, DNS)
    assert gone.status_code == 412
    ok = await call(http, "DELETE", zone_path("example.com"), headers | {"if-match": etag}, DNS)
    assert ok.status_code == 200


async def test_the_zone_limit_is_checked_and_a_zone_that_exists_may_still_change(
    http: httpx.AsyncClient, headers: dict[str, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    switch(monkeypatch, "NETWORK_DNS_ENABLED", NETWORK_AZURE_ZONE_LIMIT="1")
    assert (await _made(http, headers)).status_code == 201
    full = await _made(http, headers, "second.example.com")
    assert full.status_code == 409
    assert error_code(full) == "QuotaExceeded"
    again = await _made(http, headers)
    assert again.status_code == 200


async def test_a_key_with_a_name_prefix_changes_only_its_own_zones(
    http: httpx.AsyncClient,
    cloud: FastAPI,
    cloud_settings: Settings,
    dns: None,
) -> None:
    limited = await bearer(http, await make_key(cloud, cloud_settings, "app-"))
    refused = await _made(http, limited, "example.com")
    assert refused.status_code == 403
    assert error_code(refused) == "AuthorizationFailed"
    made = await _made(http, limited, "app-site.example.com")
    assert made.status_code == 201
    seen = await call(http, "GET", LIST, limited, DNS)
    assert [item["name"] for item in seen.json()["value"]] == ["app-site.example.com"]


async def test_deleting_a_zone_removes_its_record_sets(
    http: httpx.AsyncClient, headers: dict[str, str], dns: None
) -> None:
    assert (await _made(http, headers)).status_code == 201
    put = await call(
        http,
        "PUT",
        zone_path("example.com", "A", "www"),
        headers,
        DNS,
        body={"properties": {"TTL": 300, "ARecords": [{"ipv4Address": "10.0.0.1"}]}},
    )
    assert put.status_code == 201
    gone = await call(http, "DELETE", zone_path("example.com"), headers, DNS)
    assert gone.status_code == 200
    assert (await _made(http, headers)).status_code == 201
    lost = await call(http, "GET", zone_path("example.com", "A", "www"), headers, DNS)
    assert lost.status_code == 404
    zone = await call(http, "GET", zone_path("example.com"), headers, DNS)
    assert zone.json()["properties"]["numberOfRecordSets"] == 2


async def test_the_dns_server_reads_the_zone_as_the_database_holds_it(
    http: httpx.AsyncClient, headers: dict[str, str], dns: None, cloud: FastAPI
) -> None:
    assert (await _made(http, headers)).status_code == 201
    sets = [
        ("A", "www", {"TTL": 300, "ARecords": [{"ipv4Address": "10.0.0.1"}]}),
        ("MX", "@", {"MXRecords": [{"preference": 10, "exchange": "mail.example.com"}]}),
        ("TXT", "@", {"TXTRecords": [{"value": ["v=spf1 -all"]}]}),
        ("CNAME", "alias", {"CNAMERecord": {"cname": "www.example.com"}}),
    ]
    for kind, relative, props in sets:
        made = await call(
            http,
            "PUT",
            zone_path("example.com", kind, relative),
            headers,
            DNS,
            body={"properties": props},
        )
        assert made.status_code == 201, kind
    async with cloud.state.sessions.begin() as session:
        (zone,) = await azure_dns.zones_source(session)
    assert zone.name == "example.com."
    codes = azure_dns.CODES
    assert zone.rrsets[("www.example.com.", codes["A"])] == (300, ["10.0.0.1"])
    assert zone.rrsets[("example.com.", codes["MX"])] == (3600, ["10 mail.example.com."])
    assert zone.rrsets[("example.com.", codes["TXT"])] == (3600, ['"v=spf1 -all"'])
    assert zone.rrsets[("alias.example.com.", codes["CNAME"])] == (3600, ["www.example.com."])
    # The zone was made at serial 1, and each of the four record calls counted one more.
    assert zone.serial == 5
