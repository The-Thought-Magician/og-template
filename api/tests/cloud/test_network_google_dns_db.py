"""Cloud DNS through the HTTP door, for the parts the first DNS tests do not reach: the zone fields
and labels and their paged list, the record sets that are added, deleted, filtered and read, the
rules of a change, the TXT, SRV and CAA data, the record set limit, and the operations that are
paged or deleted. Each refusal is checked with its status, and each list is read back."""

from collections.abc import Iterator
from typing import Any

import httpx
import pytest

from app.cloud.network.settings_google import google_network_settings

from .network_google_support import (
    DNS,
    DNS_AUD,
    Google,
    google,  # noqa: F401 (the fixtures are used by name)
    switches,  # noqa: F401 (the fixtures are used by name)
)

ZONE_A = f"{DNS}/zone-a"
CHANGES = f"{ZONE_A}/changes"
WWW = {"name": "www.zone-a.test.", "type": "A", "ttl": 300, "rrdatas": ["192.0.2.1"]}


@pytest.fixture
def one_record_set(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    monkeypatch.setenv("GOOGLE_NETWORK_MAX_RRSETS_PER_ZONE", "1")
    google_network_settings.cache_clear()
    yield
    google_network_settings.cache_clear()


async def _zone(google: Google, name: str = "zone-a") -> httpx.Response:
    return await google.send(DNS_AUD, "POST", DNS, {"name": name, "dnsName": f"{name}.test."})


async def _change(google: Google, body: dict[str, Any]) -> httpx.Response:
    return await google.send(DNS_AUD, "POST", CHANGES, body)


async def test_zone_fields_labels_and_the_zone_list_are_checked(google: Google) -> None:
    refused: list[tuple[dict[str, Any], int]] = [
        ({"name": "z1", "dnsName": "z1.test.", "visibility": "internal"}, 400),
        ({"name": "z2", "dnsName": "z2.test.", "labels": {str(i): "v" for i in range(65)}}, 400),
        ({"name": "z3", "dnsName": "z3.test.", "privateVisibilityConfig": {"networks": [{}]}}, 501),
        ({"name": "z4", "dnsName": "z4.test.", "cloudLoggingConfig": {"enableLogging": True}}, 501),
    ]
    for body, status in refused:
        made = await google.send(DNS_AUD, "POST", DNS, body)
        assert made.status_code == status, f"{body['name']}: {made.text}"
    assert (await _zone(google, "zone-a")).status_code == 200
    assert (await _zone(google, "zone-b")).status_code == 200
    page = await google.send(DNS_AUD, "GET", DNS, params={"maxResults": 1})
    assert len(page.json()["managedZones"]) == 1
    second = await google.send(
        DNS_AUD, "GET", DNS, params={"maxResults": 1, "pageToken": page.json()["nextPageToken"]}
    )
    assert second.json()["managedZones"][0]["name"] == "zone-b"
    labels = await google.send(DNS_AUD, "PATCH", ZONE_A, {"labels": {"env": "test"}})
    assert labels.status_code == 200, labels.text
    read = await google.send(DNS_AUD, "GET", ZONE_A)
    assert read.json()["labels"] == {"env": "test"}
    moved = await google.send(DNS_AUD, "PATCH", ZONE_A, {"visibility": "private"})
    assert moved.status_code == 501, "a zone cannot change its visibility"
    project = await google.send(DNS_AUD, "GET", "/dns/v1/projects/p1")
    assert project.json()["id"] == "p1"


async def test_changes_and_record_sets_are_checked_before_they_are_kept(google: Google) -> None:
    assert (await _zone(google)).status_code == 200
    bad_changes: list[tuple[dict[str, Any], int]] = [
        ({"additions": "x"}, 400),
        ({}, 400),
        ({"additions": ["x"]}, 400),
        ({"additions": [{**WWW, "ttl": "300"}]}, 400),
        ({"additions": [{**WWW, "ttl": -1}]}, 400),
        ({"additions": [{**WWW, "rrdatas": "x"}]}, 400),
        ({"additions": [{**WWW, "name": "other.test."}]}, 400),
        (
            {
                "additions": [
                    {"name": "zone-a.test.", "type": "CNAME", "ttl": 300, "rrdatas": ["x.test."]}
                ]
            },
            400,
        ),
        ({"deletions": [WWW]}, 400),
        ({"additions": [{**WWW, "type": "TXT", "rrdatas": ['"' + "x" * 256 + '"']}]}, 400),
        ({"additions": [{**WWW, "type": "TXT", "rrdatas": [""]}]}, 400),
    ]
    for body, status in bad_changes:
        made = await _change(google, body)
        assert made.status_code == status, f"{body}: {made.status_code} {made.text}"
    assert (await _change(google, {"additions": [WWW]})).status_code == 200
    again = await _change(google, {"additions": [WWW]})
    assert again.status_code == 409, "a record set that is already there is refused"
    other_ttl = await _change(google, {"deletions": [{**WWW, "ttl": 999}]})
    assert other_ttl.status_code == 400, "a record set to delete must be as it is kept"
    escaped = {"name": "t.zone-a.test.", "type": "TXT", "ttl": 300, "rrdatas": ['"a\\"b" "c"']}
    assert (await _change(google, {"additions": [escaped]})).status_code == 200
    srv = {
        "name": "_sip._tcp.zone-a.test.",
        "type": "SRV",
        "ttl": 300,
        "rrdatas": ["10 20 5060 sip.zone-a.test."],
    }
    caa = {"name": "caa.zone-a.test.", "type": "CAA", "ttl": 300, "rrdatas": ['0 issue "ca.test"']}
    assert (await _change(google, {"additions": [srv, caa]})).status_code == 200
    created = await google.send(
        DNS_AUD,
        "POST",
        f"{ZONE_A}/rrsets",
        {"name": "new.zone-a.test.", "type": "A", "ttl": 300, "rrdatas": ["192.0.2.5"]},
    )
    assert created.status_code == 200, created.text
    apex = await google.send(DNS_AUD, "GET", f"{ZONE_A}/rrsets/zone-a.test./NS")
    assert apex.json()["rrdatas"], "the zone's own NS records are read"
    found = await google.send(
        DNS_AUD, "GET", f"{ZONE_A}/rrsets", params={"name": "www.zone-a.test.", "type": "a"}
    )
    assert [item["name"] for item in found.json()["rrsets"]] == ["www.zone-a.test."]
    absent = f"{ZONE_A}/rrsets/absent.zone-a.test./A"
    assert (await google.send(DNS_AUD, "PATCH", absent, {"ttl": 60})).status_code == 404
    assert (await google.send(DNS_AUD, "DELETE", absent)).status_code == 404
    first = await google.send(DNS_AUD, "GET", CHANGES, params={"maxResults": 1})
    assert first.json()["nextPageToken"], "the changes are paged"
    assert (await google.send(DNS_AUD, "GET", f"{CHANGES}/999")).status_code == 404
    assert (await google.send(DNS_AUD, "GET", f"{CHANGES}/abc")).status_code == 404


async def test_a_zone_holds_no_more_record_sets_than_the_machine_allows(
    google: Google, one_record_set: None
) -> None:
    assert (await _zone(google)).status_code == 200
    two = [WWW, {**WWW, "name": "mail.zone-a.test."}]
    assert (await _change(google, {"additions": two})).status_code == 400


async def test_operations_of_a_zone_are_paged_and_one_is_deleted(google: Google) -> None:
    assert (await _zone(google, "zone-a")).status_code == 200
    assert (await _zone(google, "zone-b")).status_code == 200
    for name in ("zone-a", "zone-b"):
        patched = await google.send(DNS_AUD, "PATCH", f"{DNS}/{name}", {"description": "d"})
        assert patched.status_code == 200, patched.text
    page = await google.send(
        DNS_AUD, "GET", "/dns/v1/projects/p1/operations", params={"maxResults": 1}
    )
    assert page.json()["nextPageToken"], "a second page of operations is there"
    zone_page = await google.send(DNS_AUD, "GET", f"{ZONE_A}/operations", params={"maxResults": 1})
    assert zone_page.status_code == 200
    op_id = zone_page.json()["operations"][0]["id"]
    deleted = await google.send(DNS_AUD, "DELETE", f"/dns/v1/projects/p1/operations/{op_id}")
    assert deleted.status_code == 200, deleted.text
    again = await google.send(DNS_AUD, "DELETE", f"/dns/v1/projects/p1/operations/{op_id}")
    assert again.status_code == 404
