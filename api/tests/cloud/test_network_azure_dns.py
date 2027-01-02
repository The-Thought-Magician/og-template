"""Azure DNS zones and record sets: the create, read, update and delete calls, every refusal, the
limits, and the zone source our DNS server reads. No Azure account is called."""

from collections.abc import Mapping

import httpx
import pytest
from fastapi import FastAPI

from app.cloud.network import azure_dns
from app.cloud.network.settings_azure import azure_network_settings
from app.cloud.network.tables_azure import AzureRecordSet

from .network_azure_support import (  # noqa: F401 (the fixtures are used by name)
    BASE,
    DNS,
    SUB,
    call,
    creds,
    error_code,
    headers,
    http,
    reset_settings,
    switch,
    zone_path,
)

LOCAL = {"location": "local"}


@pytest.fixture
def dns(monkeypatch: pytest.MonkeyPatch) -> None:
    switch(monkeypatch, "NETWORK_DNS_ENABLED")


async def _zone(
    http: httpx.AsyncClient, headers: dict[str, str], name: str = "example.com"
) -> None:
    made = await call(http, "PUT", zone_path(name), headers, DNS, body=LOCAL)
    assert made.status_code == 201, made.text


async def _set(
    http: httpx.AsyncClient,
    headers: dict[str, str],
    record_type: str,
    relative: str,
    props: Mapping[str, object],
    zone: str = "example.com",
) -> httpx.Response:
    path = zone_path(zone, record_type, relative)
    return await call(http, "PUT", path, headers, DNS, body={"properties": props})


async def test_a_zone_is_made_read_updated_and_deleted(
    http: httpx.AsyncClient, headers: dict[str, str], dns: None
) -> None:
    made = await call(
        http, "PUT", zone_path("example.com"), headers, DNS, body=LOCAL | {"tags": {"a": "b"}}
    )
    assert made.status_code == 201
    body = made.json()
    assert body["type"] == "Microsoft.Network/dnsZones"
    assert body["properties"]["numberOfRecordSets"] == 2
    assert body["properties"]["nameServers"] == ["ns1.local.", "ns2.local."]
    again = await call(http, "PUT", zone_path("example.com"), headers, DNS, body=LOCAL)
    assert again.status_code == 200
    got = await call(http, "GET", zone_path("example.com"), headers, DNS)
    assert got.json()["tags"] == {}
    patched = await call(
        http, "PATCH", zone_path("example.com"), headers, DNS, body={"tags": {"x": "y"}}
    )
    assert patched.json()["tags"] == {"x": "y"}
    gone = await call(http, "DELETE", zone_path("example.com"), headers, DNS)
    assert gone.status_code == 200
    missing = await call(http, "GET", zone_path("example.com"), headers, DNS)
    assert missing.status_code == 404
    assert error_code(missing) == "ResourceNotFound"


async def test_zones_are_listed_for_the_group_and_the_subscription(
    http: httpx.AsyncClient, headers: dict[str, str], dns: None
) -> None:
    await _zone(http, headers, "one.example.com")
    await _zone(http, headers, "two.example.com")
    in_group = await call(http, "GET", f"{BASE}/Microsoft.Network/dnsZones", headers, DNS)
    assert {item["name"] for item in in_group.json()["value"]} == {
        "one.example.com",
        "two.example.com",
    }
    everywhere = await call(
        http, "GET", f"/subscriptions/{SUB}/providers/Microsoft.Network/dnszones", headers, DNS
    )
    assert len(everywhere.json()["value"]) == 2
    other = await call(
        http,
        "GET",
        f"/subscriptions/{SUB}/resourceGroups/other/providers/Microsoft.Network/dnsZones",
        headers,
        DNS,
    )
    assert other.json()["value"] == []


async def test_a_zone_is_refused_when_invalid_private_or_taken(
    http: httpx.AsyncClient, headers: dict[str, str], dns: None
) -> None:
    single = await call(http, "PUT", zone_path("localhost"), headers, DNS, body=LOCAL)
    assert error_code(single) == "InvalidResourceName"
    private = await call(
        http,
        "PUT",
        zone_path("private.example.com"),
        headers,
        DNS,
        body=LOCAL | {"properties": {"zoneType": "Private"}},
    )
    assert error_code(private) == "NotSupported"
    await _zone(http, headers)
    other_group = await http.put(
        f"/subscriptions/{SUB}/resourceGroups/other/providers/Microsoft.Network/dnsZones/example.com",
        params={"api-version": DNS},
        headers=headers,
        json=LOCAL,
    )
    assert other_group.status_code == 409
    assert error_code(other_group) == "Conflict"


async def test_the_zone_limit_is_enforced(
    http: httpx.AsyncClient, headers: dict[str, str], dns: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("NETWORK_AZURE_ZONE_LIMIT", "1")
    await _zone(http, headers, "one.example.com")
    full = await call(http, "PUT", zone_path("two.example.com"), headers, DNS, body=LOCAL)
    assert full.status_code == 409
    assert error_code(full) == "QuotaExceeded"


async def test_the_apex_holds_the_start_of_authority_and_the_name_servers(
    http: httpx.AsyncClient, headers: dict[str, str], dns: None
) -> None:
    await _zone(http, headers)
    listed = await call(http, "GET", zone_path("example.com", "all"), headers, DNS)
    names = {(item["properties"].get("fqdn"), item["type"]) for item in listed.json()["value"]}
    assert ("example.com.", "Microsoft.Network/dnsZones/SOA") in names
    assert ("example.com.", "Microsoft.Network/dnsZones/NS") in names


async def test_a_record_set_is_written_read_and_listed(
    http: httpx.AsyncClient, headers: dict[str, str], dns: None
) -> None:
    await _zone(http, headers)
    made = await _set(
        http, headers, "A", "www", {"TTL": 300, "ARecords": [{"ipv4Address": "192.0.2.1"}]}
    )
    assert made.status_code == 201, made.text
    assert made.json()["properties"]["fqdn"] == "www.example.com."
    updated = await _set(http, headers, "A", "www", {"ARecords": [{"ipv4Address": "192.0.2.2"}]})
    assert updated.status_code == 200
    got = await call(http, "GET", zone_path("example.com", "A", "www"), headers, DNS)
    # A PUT replaces the set, so a TTL it does not send is the default, 3600 seconds.
    assert got.json()["properties"]["TTL"] == 3600
    typed = await call(http, "GET", zone_path("example.com", "A"), headers, DNS)
    assert [item["name"] for item in typed.json()["value"]] == ["www"]
    filtered = await call(
        http,
        "GET",
        zone_path("example.com", "all"),
        headers,
        DNS,
        extra={"$recordsetnamesuffix": "zz"},
    )
    assert all(item["name"].endswith("zz") for item in filtered.json()["value"])


async def test_a_patch_keeps_what_it_does_not_send(
    http: httpx.AsyncClient, headers: dict[str, str], dns: None
) -> None:
    await _zone(http, headers)
    await _set(http, headers, "A", "api", {"TTL": 60, "ARecords": [{"ipv4Address": "192.0.2.9"}]})
    patched = await call(
        http,
        "PATCH",
        zone_path("example.com", "A", "api"),
        headers,
        DNS,
        body={"properties": {"TTL": 120}},
    )
    assert patched.status_code == 200
    props = patched.json()["properties"]
    assert props["TTL"] == 120
    assert props["ARecords"] == [{"ipv4Address": "192.0.2.9"}]


@pytest.mark.parametrize(
    ("record_type", "props"),
    [
        ("A", {"ARecords": [{"ipv4Address": "::1"}]}),
        ("A", {"ARecords": [{"ipv4Address": "not-an-address"}]}),
        ("AAAA", {"AAAARecords": [{"ipv6Address": "192.0.2.1"}]}),
        ("MX", {"MXRecords": [{"preference": 70000, "exchange": "mail.example.com"}]}),
        ("SRV", {"SRVRecords": [{"priority": 1, "weight": 1, "port": 1, "target": "x y"}]}),
        ("TXT", {"TXTRecords": [{"value": ['say "hi"']}]}),
        ("TXT", {"TXTRecords": [{"value": ["back\\slash"]}]}),
        ("CAA", {"caaRecords": [{"flags": 0, "tag": "other", "value": "ca.example"}]}),
        ("CNAME", {"CNAMERecord": {"cname": "a.example.com"}, "ARecords": []}),
        ("PTR", {"PTRRecords": []}),
        ("NS", {"NSRecords": [{"nsdname": "ns.example.com", "extra": 1}]}),
    ],
)
async def test_a_bad_value_is_refused(
    http: httpx.AsyncClient,
    headers: dict[str, str],
    dns: None,
    record_type: str,
    props: Mapping[str, object],
) -> None:
    await _zone(http, headers)
    response = await _set(http, headers, record_type, "bad", props)
    assert response.status_code == 400, response.text
    assert error_code(response) in ("InvalidRequestContent", "NotSupported")


async def test_the_soa_and_the_apex_cname_are_refused(
    http: httpx.AsyncClient, headers: dict[str, str], dns: None
) -> None:
    await _zone(http, headers)
    soa = {
        "SOARecord": {
            "host": "a.b",
            "email": "c.d",
            "serialNumber": 1,
            "refreshTime": 1,
            "retryTime": 1,
            "expireTime": 1,
            "minimumTTL": 1,
        }
    }
    root_soa = await _set(http, headers, "SOA", "sub", soa)
    assert error_code(root_soa) == "NotSupported"
    apex = await _set(http, headers, "CNAME", "@", {"CNAMERecord": {"cname": "x.example.com"}})
    assert error_code(apex) == "NotSupported"
    removed = await call(http, "DELETE", zone_path("example.com", "SOA", "@"), headers, DNS)
    assert error_code(removed) == "NotSupported"


async def test_a_cname_cannot_share_a_name(
    http: httpx.AsyncClient, headers: dict[str, str], dns: None
) -> None:
    await _zone(http, headers)
    await _set(http, headers, "A", "shared", {"ARecords": [{"ipv4Address": "192.0.2.3"}]})
    clash = await _set(
        http, headers, "CNAME", "shared", {"CNAMERecord": {"cname": "x.example.com"}}
    )
    assert clash.status_code == 409
    await _set(http, headers, "CNAME", "alias", {"CNAMERecord": {"cname": "x.example.com"}})
    second = await _set(http, headers, "A", "alias", {"ARecords": [{"ipv4Address": "192.0.2.4"}]})
    assert second.status_code == 409


async def test_the_value_and_set_limits_are_enforced(
    http: httpx.AsyncClient, headers: dict[str, str], dns: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("NETWORK_AZURE_RECORD_VALUE_LIMIT", "1")
    monkeypatch.setenv("NETWORK_AZURE_RECORD_SET_LIMIT", "3")
    azure_network_settings.cache_clear()
    await _zone(http, headers)
    many = await _set(
        http,
        headers,
        "A",
        "many",
        {"ARecords": [{"ipv4Address": "192.0.2.5"}, {"ipv4Address": "192.0.2.6"}]},
    )
    assert many.status_code == 400
    # The zone holds its SOA and NS, so one more set fits and the next one does not.
    third = await _set(http, headers, "A", "third", {"ARecords": [{"ipv4Address": "192.0.2.7"}]})
    assert third.status_code == 201
    full = await _set(http, headers, "A", "fourth", {"ARecords": [{"ipv4Address": "192.0.2.8"}]})
    assert full.status_code == 409
    assert error_code(full) == "QuotaExceeded"


async def test_a_record_set_is_deleted_and_a_missing_one_is_a_no_op(
    http: httpx.AsyncClient, headers: dict[str, str], dns: None
) -> None:
    await _zone(http, headers)
    await _set(http, headers, "A", "gone", {"ARecords": [{"ipv4Address": "192.0.2.8"}]})
    deleted = await call(http, "DELETE", zone_path("example.com", "A", "gone"), headers, DNS)
    assert deleted.status_code == 200
    again = await call(http, "DELETE", zone_path("example.com", "A", "gone"), headers, DNS)
    assert again.status_code == 204
    missing = await call(http, "GET", zone_path("example.com", "A", "gone"), headers, DNS)
    assert missing.status_code == 404


async def test_a_record_set_with_a_stale_etag_is_refused(
    http: httpx.AsyncClient, headers: dict[str, str], dns: None
) -> None:
    await _zone(http, headers)
    await _set(http, headers, "A", "tag", {"ARecords": [{"ipv4Address": "192.0.2.10"}]})
    stale = await call(
        http, "DELETE", zone_path("example.com", "A", "tag"), headers | {"if-match": "nope"}, DNS
    )
    assert stale.status_code == 412


async def test_a_call_this_server_does_not_run_is_not_found(
    http: httpx.AsyncClient, headers: dict[str, str], dns: None
) -> None:
    await _zone(http, headers)
    not_run = [
        ("PUT", f"{BASE}/Microsoft.Network/dnsZones"),
        ("POST", zone_path("example.com")),
        ("PUT", zone_path("example.com", "A")),
        ("GET", zone_path("example.com", "A", "www", "extra")),
    ]
    for method, path in not_run:
        response = await call(http, method, path, headers, DNS)
        assert response.status_code == 404, path
        assert error_code(response) == "NotFound"


async def test_a_zone_patch_without_tags_keeps_them(
    http: httpx.AsyncClient, headers: dict[str, str], dns: None
) -> None:
    await _zone(http, headers)
    await call(http, "PATCH", zone_path("example.com"), headers, DNS, body={"tags": {"x": "y"}})
    patched = await call(http, "PATCH", zone_path("example.com"), headers, DNS, body=LOCAL)
    assert patched.status_code == 200
    assert patched.json()["tags"] == {"x": "y"}


async def test_a_record_set_of_an_unknown_type_is_refused(
    http: httpx.AsyncClient, headers: dict[str, str], dns: None
) -> None:
    await _zone(http, headers)
    response = await call(http, "GET", zone_path("example.com", "MADE_UP", "x"), headers, DNS)
    assert response.status_code == 400
    listed = await call(http, "GET", zone_path("example.com", "MADE_UP"), headers, DNS)
    assert error_code(listed) == "InvalidRequestContent"


async def test_the_zone_source_answers_the_records_and_counts_each_change(
    http: httpx.AsyncClient, headers: dict[str, str], dns: None, cloud: FastAPI
) -> None:
    await _zone(http, headers)
    await _set(http, headers, "A", "www", {"TTL": 60, "ARecords": [{"ipv4Address": "192.0.2.11"}]})
    await _set(
        http,
        headers,
        "MX",
        "@",
        {"MXRecords": [{"preference": 10, "exchange": "mail.example.com"}]},
    )
    await _set(http, headers, "AAAA", "www", {"AAAARecords": [{"ipv6Address": "2001:db8::1"}]})
    await _set(http, headers, "PTR", "1", {"PTRRecords": [{"ptrdname": "host.example.com"}]})
    await _set(
        http,
        headers,
        "SRV",
        "sip",
        {"SRVRecords": [{"priority": 1, "weight": 2, "port": 443, "target": "web.example.com"}]},
    )
    await _set(
        http,
        headers,
        "CAA",
        "@",
        {"caaRecords": [{"flags": 0, "tag": "issue", "value": "ca.example"}]},
    )
    async with cloud.state.sessions.begin() as session:
        found = await azure_dns.zones_source(session)
    (zone,) = [each for each in found if each.name == "example.com."]
    assert zone.rrsets[("www.example.com.", 1)] == (60, ["192.0.2.11"])
    assert zone.rrsets[("example.com.", 15)][1] == ["10 mail.example.com."]
    assert zone.rrsets[("www.example.com.", 28)][1] == ["2001:db8::1"]
    assert zone.rrsets[("1.example.com.", 12)][1] == ["host.example.com."]
    assert zone.rrsets[("sip.example.com.", 33)][1] == ["1 2 443 web.example.com."]
    assert zone.rrsets[("example.com.", 257)][1] == ['0 issue "ca.example"']
    assert zone.rrsets[("example.com.", 6)][1][0].startswith("ns1.local. hostmaster.local. ")
    assert zone.serial >= 3


async def test_the_zone_source_is_empty_without_zones(cloud: FastAPI) -> None:
    async with cloud.state.sessions.begin() as session:
        assert await azure_dns.zones_source(session) == []


async def test_the_record_row_is_the_table_row(
    http: httpx.AsyncClient, headers: dict[str, str], dns: None, cloud: FastAPI
) -> None:
    await _zone(http, headers)
    await _set(http, headers, "TXT", "note", {"TXTRecords": [{"value": ["hello", "there"]}]})
    async with cloud.state.sessions.begin() as session:
        row = await session.get(AzureRecordSet, ("example.com", "note", "TXT"))
    assert row is not None and row.values["TXTRecords"][0]["value"] == ["hello", "there"]


async def test_a_zone_is_not_seen_from_another_group(
    http: httpx.AsyncClient, headers: dict[str, str], dns: None
) -> None:
    await _zone(http, headers)
    elsewhere = await http.get(
        f"/subscriptions/{SUB}/resourceGroups/other/providers/Microsoft.Network/dnsZones/example.com",
        params={"api-version": DNS},
        headers=headers,
    )
    assert elsewhere.status_code == 404


async def test_the_record_limit_is_read_from_the_environment(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("NETWORK_AZURE_RECORD_SET_LIMIT", "7")
    azure_network_settings.cache_clear()
    assert azure_network_settings().network_azure_record_set_limit == 7
