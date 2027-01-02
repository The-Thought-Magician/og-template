"""Azure DNS record sets over the HTTP door, against the database: every record type made, read,
listed, changed and deleted; the SOA serial; the CNAME rules; the checks of names and values; the
limits of a zone; and the etag and the key's prefix. Zones are in test_network_azure_db_zones.py."""

from collections.abc import Mapping

import httpx
import pytest
from fastapi import FastAPI

from app.config import Settings

from .network_azure_support import (  # noqa: F401 (the fixtures are used by name)
    DNS,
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

A_PROPS = {"TTL": 300, "ARecords": [{"ipv4Address": "10.0.0.1"}]}
CNAME_PROPS = {"CNAMERecord": {"cname": "www.example.com"}}
SOA = {
    "host": "ns1.local",
    "email": "hostmaster.local",
    "serialNumber": 1,
    "refreshTime": 3600,
    "retryTime": 600,
    "expireTime": 2419200,
    "minimumTTL": 300,
}
SETS = [
    ("A", "www", A_PROPS),
    ("AAAA", "www", {"AAAARecords": [{"ipv6Address": "2001:db8::1"}]}),
    ("CNAME", "alias", CNAME_PROPS),
    ("MX", "@", {"MXRecords": [{"preference": 10, "exchange": "mail.example.com"}]}),
    ("NS", "sub", {"NSRecords": [{"nsdname": "ns1.other.example.net"}]}),
    ("PTR", "1", {"PTRRecords": [{"ptrdname": "www.example.com"}]}),
    (
        "SRV",
        "_sip._tcp",
        {"SRVRecords": [{"priority": 1, "weight": 5, "port": 5060, "target": "sip.example.com"}]},
    ),
    ("TXT", "@", {"TXTRecords": [{"value": ["v=spf1 -all"]}]}),
    ("CAA", "@", {"caaRecords": [{"flags": 0, "tag": "issue", "value": "letsencrypt.org"}]}),
]
# Each value that cannot be answered, with the code it is refused with. None is kept.
BAD_VALUES = [
    ("A", {"ARecords": []}, "InvalidRequestContent"),
    ("A", {"ARecords": [{"ipv4Address": "2001:db8::1"}]}, "InvalidRequestContent"),
    ("A", {"ARecords": [{"ipv4Address": "10.0.0.1", "extra": 1}]}, "InvalidRequestContent"),
    ("A", {}, "InvalidRequestContent"),
    ("A", {"ARecords": [{"ipv4Address": "10.0.0.1"}], "TTL": 0}, "InvalidRequestContent"),
    ("A", {"ARecords": [{"ipv4Address": "10.0.0.1"}], "TTL": True}, "InvalidRequestContent"),
    (
        "A",
        {"ARecords": [{"ipv4Address": "10.0.0.1"}], "metadata": {"a": 1}},
        "InvalidRequestContent",
    ),
    (
        "A",
        {"ARecords": [{"ipv4Address": "10.0.0.1"}], "metadata": {str(n): "x" for n in range(51)}},
        "InvalidRequestContent",
    ),
    ("A", {"ARecords": [{"ipv4Address": "10.0.0.1"}], "AAAARecords": []}, "NotSupported"),
    (
        "A",
        {"ARecords": [{"ipv4Address": "10.0.0.1"}], "targetResource": {"id": "x"}},
        "NotSupported",
    ),
    ("A", {"ARecords": [{"ipv4Address": "10.0.0.1"}], "bogus": 1}, "NotSupported"),
    ("AAAA", {"AAAARecords": [{"ipv6Address": "10.0.0.1"}]}, "InvalidRequestContent"),
    ("CNAME", {"CNAMERecord": {}}, "InvalidRequestContent"),
    ("CNAME", {"CNAMERecord": []}, "InvalidRequestContent"),
    ("CNAME", {}, "InvalidRequestContent"),
    ("NS", {"NSRecords": [{"nsdname": "bad!name"}]}, "InvalidRequestContent"),
    ("PTR", {"PTRRecords": [{"ptrdname": ""}]}, "InvalidRequestContent"),
    (
        "MX",
        {"MXRecords": [{"preference": 70000, "exchange": "mail.example.com"}]},
        "InvalidRequestContent",
    ),
    (
        "MX",
        {"MXRecords": [{"preference": True, "exchange": "mail.example.com"}]},
        "InvalidRequestContent",
    ),
    ("MX", {"MXRecords": [{"preference": 10, "exchange": "bad!name"}]}, "InvalidRequestContent"),
    (
        "SRV",
        {"SRVRecords": [{"priority": 1, "weight": 1, "port": 70000, "target": "a.example.com"}]},
        "InvalidRequestContent",
    ),
    (
        "CAA",
        {"caaRecords": [{"flags": 0, "tag": ["issue"], "value": "x"}]},
        "InvalidRequestContent",
    ),
    ("CAA", {"caaRecords": [{"flags": 0, "tag": "bogus", "value": "x"}]}, "InvalidRequestContent"),
    (
        "CAA",
        {"caaRecords": [{"flags": 0, "tag": "issue", "value": 'a"b'}]},
        "InvalidRequestContent",
    ),
    ("TXT", {"TXTRecords": [{}]}, "InvalidRequestContent"),
    ("TXT", {"TXTRecords": [{"value": ['say "hi"']}]}, "InvalidRequestContent"),
    ("TXT", {"TXTRecords": [{"value": []}]}, "InvalidRequestContent"),
    ("TXT", {"TXTRecords": [{"value": ["x" * 256]}]}, "InvalidRequestContent"),
]


@pytest.fixture
def dns(monkeypatch: pytest.MonkeyPatch) -> None:
    switch(monkeypatch, "NETWORK_DNS_ENABLED")


async def _zone(http: httpx.AsyncClient, headers: dict[str, str]) -> None:
    made = await call(
        http, "PUT", zone_path("example.com"), headers, DNS, body={"location": "local"}
    )
    assert made.status_code == 201, made.text


async def _put(
    http: httpx.AsyncClient,
    headers: dict[str, str],
    kind: str,
    relative: str,
    props: Mapping[str, object],
) -> httpx.Response:
    path = zone_path("example.com", kind, relative)
    return await call(http, "PUT", path, headers, DNS, body={"properties": props})


async def _get(http: httpx.AsyncClient, headers: dict[str, str], path: str) -> httpx.Response:
    return await call(http, "GET", path, headers, DNS)


async def test_every_record_type_is_made_read_and_listed(
    http: httpx.AsyncClient, headers: dict[str, str], dns: None
) -> None:
    await _zone(http, headers)
    for kind, relative, props in SETS:
        made = await _put(http, headers, kind, relative, props)
        assert made.status_code == 201, kind
        got = await _get(http, headers, zone_path("example.com", kind, relative))
        assert got.status_code == 200, kind
        assert got.json()["type"] == f"Microsoft.Network/dnsZones/{kind}"
        assert got.json()["name"] == relative
        listed = await _get(http, headers, zone_path("example.com", kind))
        assert relative in [item["name"] for item in listed.json()["value"]], kind
    everything = await _get(http, headers, zone_path("example.com", "all"))
    # The SOA and the NS of the apex are made with the zone, and one set is made per row above.
    assert len(everything.json()["value"]) == 2 + len(SETS)


async def test_a_record_set_is_changed_and_a_patch_keeps_what_it_does_not_send(
    http: httpx.AsyncClient, headers: dict[str, str], dns: None
) -> None:
    await _zone(http, headers)
    made = await _put(
        http,
        headers,
        "A",
        "www",
        {"TTL": 300, "metadata": {"team": "web"}, "ARecords": [{"ipv4Address": "10.0.0.1"}]},
    )
    assert made.status_code == 201
    path = zone_path("example.com", "A", "www")
    kept = await call(http, "PATCH", path, headers, DNS, body={"properties": {"TTL": 60}})
    assert kept.status_code == 200
    assert kept.json()["properties"]["TTL"] == 60
    assert kept.json()["properties"]["metadata"] == {"team": "web"}
    assert kept.json()["properties"]["ARecords"] == [{"ipv4Address": "10.0.0.1"}]
    moved = await call(
        http,
        "PATCH",
        path,
        headers,
        DNS,
        body={"properties": {"ARecords": [{"ipv4Address": "10.0.0.2"}]}},
    )
    assert moved.json()["properties"]["TTL"] == 60
    assert moved.json()["properties"]["ARecords"] == [{"ipv4Address": "10.0.0.2"}]
    gone = await call(http, "DELETE", path, headers, DNS)
    assert gone.status_code == 200
    assert (await _get(http, headers, path)).status_code == 404
    again = await call(http, "DELETE", path, headers, DNS)
    assert again.status_code == 204


async def test_every_change_counts_one_more_in_the_soa_serial(
    http: httpx.AsyncClient, headers: dict[str, str], dns: None
) -> None:
    await _zone(http, headers)
    apex = zone_path("example.com", "SOA", "@")
    first = await _get(http, headers, apex)
    assert first.json()["properties"]["SOARecord"]["serialNumber"] == 1
    assert (await _put(http, headers, "A", "www", A_PROPS)).status_code == 201
    second = await _get(http, headers, apex)
    assert second.json()["properties"]["SOARecord"]["serialNumber"] == 2
    await call(http, "DELETE", zone_path("example.com", "A", "www"), headers, DNS)
    third = await _get(http, headers, apex)
    assert third.json()["properties"]["SOARecord"]["serialNumber"] == 3


async def test_the_soa_is_changed_at_the_apex_and_never_made_elsewhere_or_removed(
    http: httpx.AsyncClient, headers: dict[str, str], dns: None
) -> None:
    await _zone(http, headers)
    elsewhere = await _put(http, headers, "SOA", "www", {"SOARecord": SOA})
    assert elsewhere.status_code == 400
    assert error_code(elsewhere) == "NotSupported"
    removed = await call(http, "DELETE", zone_path("example.com", "SOA", "@"), headers, DNS)
    assert removed.status_code == 400
    assert error_code(removed) == "NotSupported"
    changed = await _put(http, headers, "SOA", "@", {"SOARecord": SOA | {"serialNumber": 50}})
    assert changed.status_code == 200
    assert changed.json()["properties"]["SOARecord"]["serialNumber"] == 51


async def test_the_list_filters_by_type_and_by_name_suffix(
    http: httpx.AsyncClient, headers: dict[str, str], dns: None
) -> None:
    await _zone(http, headers)
    assert (await _put(http, headers, "A", "www", A_PROPS)).status_code == 201
    assert (await _put(http, headers, "A", "api", A_PROPS)).status_code == 201
    assert (
        await _put(http, headers, "TXT", "www", {"TXTRecords": [{"value": ["x"]}]})
    ).status_code == 201
    typed = await _get(http, headers, zone_path("example.com", "A"))
    assert sorted(item["name"] for item in typed.json()["value"]) == ["api", "www"]
    suffixed = await call(
        http,
        "GET",
        zone_path("example.com", "all"),
        headers,
        DNS,
        extra={"$recordsetnamesuffix": "api"},
    )
    assert [item["name"] for item in suffixed.json()["value"]] == ["api"]
    unknown = await _get(http, headers, zone_path("example.com", "FOO"))
    assert unknown.status_code == 400
    assert error_code(unknown) == "InvalidRequestContent"


async def test_a_record_type_and_name_are_checked_and_a_missing_set_is_not_found(
    http: httpx.AsyncClient, headers: dict[str, str], dns: None
) -> None:
    await _zone(http, headers)
    wrong_type = await _put(http, headers, "FOO", "www", A_PROPS)
    assert wrong_type.status_code == 400
    assert error_code(wrong_type) == "InvalidRequestContent"
    for relative in ("bad!name", "-www"):
        bad_name = await _put(http, headers, "A", relative, A_PROPS)
        assert bad_name.status_code == 400, relative
        assert error_code(bad_name) == "InvalidResourceName"
    missing = await _get(http, headers, zone_path("example.com", "A", "nothere"))
    assert missing.status_code == 404
    assert error_code(missing) == "ResourceNotFound"
    posted = await call(http, "POST", zone_path("example.com", "A", "www"), headers, DNS)
    assert posted.status_code == 404
    assert error_code(posted) == "NotFound"


async def test_a_cname_cannot_sit_at_the_apex_or_beside_another_set(
    http: httpx.AsyncClient, headers: dict[str, str], dns: None
) -> None:
    await _zone(http, headers)
    apex = await _put(http, headers, "CNAME", "@", CNAME_PROPS)
    assert apex.status_code == 400
    assert error_code(apex) == "NotSupported"
    assert (await _put(http, headers, "A", "alias", A_PROPS)).status_code == 201
    clash = await _put(http, headers, "CNAME", "alias", CNAME_PROPS)
    assert clash.status_code == 409
    assert error_code(clash) == "Conflict"
    assert (await _put(http, headers, "CNAME", "www", CNAME_PROPS)).status_code == 201
    beside = await _put(http, headers, "A", "www", A_PROPS)
    assert beside.status_code == 409
    assert error_code(beside) == "Conflict"
    again = await _put(http, headers, "CNAME", "www", CNAME_PROPS)
    assert again.status_code == 200


@pytest.mark.parametrize(("kind", "props", "code"), BAD_VALUES)
async def test_a_record_value_that_cannot_be_answered_is_refused_and_not_kept(
    http: httpx.AsyncClient,
    headers: dict[str, str],
    dns: None,
    kind: str,
    props: Mapping[str, object],
    code: str,
) -> None:
    await _zone(http, headers)
    response = await _put(http, headers, kind, "case", props)
    assert response.status_code == 400, (kind, props)
    assert error_code(response) == code
    gone = await _get(http, headers, zone_path("example.com", kind, "case"))
    assert gone.status_code == 404


async def test_the_value_and_record_set_limits_are_checked(
    http: httpx.AsyncClient, headers: dict[str, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    switch(monkeypatch, "NETWORK_DNS_ENABLED", NETWORK_AZURE_RECORD_VALUE_LIMIT="2")
    await _zone(http, headers)
    many = {"ARecords": [{"ipv4Address": f"10.0.0.{n}"} for n in (1, 2, 3)]}
    refused = await _put(http, headers, "A", "www", many)
    assert refused.status_code == 400
    assert error_code(refused) == "InvalidRequestContent"
    switch(monkeypatch, "NETWORK_DNS_ENABLED", NETWORK_AZURE_RECORD_SET_LIMIT="3")
    # The zone holds its SOA and NS already, so one more set fits and the next one does not.
    assert (await _put(http, headers, "A", "www", A_PROPS)).status_code == 201
    full = await _put(http, headers, "A", "api", A_PROPS)
    assert full.status_code == 409
    assert error_code(full) == "QuotaExceeded"


async def test_a_record_set_etag_is_checked_before_a_change_or_a_delete(
    http: httpx.AsyncClient, headers: dict[str, str], dns: None
) -> None:
    await _zone(http, headers)
    made = await _put(http, headers, "A", "www", A_PROPS)
    etag = made.json()["etag"]
    path = zone_path("example.com", "A", "www")
    stale = headers | {"if-match": "old"}
    refused = await call(http, "PUT", path, stale, DNS, body={"properties": A_PROPS})
    assert refused.status_code == 412
    assert error_code(refused) == "PreconditionFailed"
    gone = await call(http, "DELETE", path, stale, DNS)
    assert gone.status_code == 412
    ok = await call(http, "DELETE", path, headers | {"if-match": etag}, DNS)
    assert ok.status_code == 200


async def test_a_key_with_a_name_prefix_cannot_read_or_change_another_zone(
    http: httpx.AsyncClient,
    headers: dict[str, str],
    cloud: FastAPI,
    cloud_settings: Settings,
    dns: None,
) -> None:
    await _zone(http, headers)
    limited = await bearer(http, await make_key(cloud, cloud_settings, "app-"))
    listed = await _get(http, limited, zone_path("example.com", "all"))
    assert listed.status_code == 403
    assert error_code(listed) == "AuthorizationFailed"
    put = await _put(http, limited, "A", "www", A_PROPS)
    assert put.status_code == 403
    assert error_code(put) == "AuthorizationFailed"
