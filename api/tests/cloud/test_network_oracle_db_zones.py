"""DNS zones through the HTTP door and the database: each change, each refusal, the names a zone may
be called by, and the zones that our DNS server is given from the rows. No cloud is called, and the
DNS server is not started: its source is read, not served."""

from typing import Any

import pytest
from fastapi import FastAPI

from app.cloud.network import oracle_dns
from app.cloud.network.dns_server import TYPE_SOA
from app.cloud.network.oracle_dns import TYPE_NS

from .network_oracle_support import (  # noqa: F401 (the fixtures are used by name)
    OTHER_COMPARTMENT,
    ZONES,
    narrow,
    net,
    other_net,
    switched,
    switched_off,
    zone_body,
)
from .topics_oracle_support import Api, oracle_app  # noqa: F401 (the fixture is used by name)

DNS = "/20180115"


async def make_zone(api: Api, name: str = "example.com") -> dict[str, Any]:
    made = await api.send("POST", ZONES, zone_body(name))
    assert made.status_code == 201
    return made.json()


async def test_a_zone_is_made_with_our_name_server(net: Api, switched: None) -> None:
    doc = await make_zone(net)
    assert doc["id"].startswith("ocid1.dnszone.oc1..")
    assert doc["name"] == "example.com"
    assert doc["zoneType"] == "PRIMARY"
    assert doc["scope"] == "GLOBAL"
    assert doc["nameservers"] == [{"rdata": "dns1.local."}]
    assert doc["serial"] == 1
    assert doc["lifecycleState"] == "ACTIVE"


async def test_a_zone_name_with_its_dot_is_the_same_zone(net: Api, switched: None) -> None:
    made = await net.send("POST", ZONES, zone_body("Example.com."))
    assert made.status_code == 201
    assert made.json()["name"] == "example.com"
    by_name = await net.send("GET", f"{ZONES}/example.com")
    assert by_name.status_code == 200
    assert by_name.json()["id"] == made.json()["id"]
    dotted = await net.send("GET", f"{ZONES}/example.com.")
    assert dotted.status_code == 200


async def test_a_zone_is_read_by_id_and_by_name(net: Api, switched: None) -> None:
    doc = await make_zone(net)
    by_id = await net.send("GET", f"{ZONES}/{doc['id']}")
    assert by_id.json()["name"] == "example.com"
    by_name = await net.send("GET", f"{ZONES}/example.com")
    assert by_name.json()["id"] == doc["id"]
    missing = await net.send("GET", f"{ZONES}/nope.example")
    assert missing.status_code == 404


@pytest.mark.parametrize(
    ("body", "sentence"),
    [
        ({"compartmentId": "ocid1.c.oc1..x"}, "The name of a zone must be a domain name."),
        (zone_body("ex ample.com"), "The name of a zone must be a domain name."),
        (zone_body("x" * 300 + ".com"), "The name of a zone must be a domain name."),
        ({"name": "example.com"}, "compartmentId is required."),
        (zone_body(zoneType="SECONDARY"), "Secondary zones is not built in this server."),
        (zone_body(scope="PRIVATE"), "Private zones, which need views is not built"),
        (zone_body(viewId="ocid1.dnsview.oc1..v"), "Views, external masters and downstreams"),
        (
            zone_body(externalMasters=[{"address": "192.0.2.1"}]),
            "Views, external masters and downstreams is not built",
        ),
    ],
)
async def test_a_bad_zone_is_refused_with_its_reason(
    net: Api, switched: None, body: dict[str, object], sentence: str
) -> None:
    response = await net.send("POST", ZONES, body)
    assert response.status_code == 400
    assert sentence in response.json()["message"]


async def test_a_zone_name_is_taken_once(net: Api, switched: None) -> None:
    await make_zone(net)
    again = await net.send("POST", ZONES, zone_body("example.com"))
    assert again.status_code == 409
    assert "already exists" in again.json()["message"]


async def test_zones_are_listed_and_filtered(net: Api, switched: None) -> None:
    await make_zone(net, "example.com")
    await make_zone(net, "example.org")
    listed = await net.send("GET", ZONES)
    assert len(listed.json()) == 2
    named = await net.send("GET", ZONES, query="name=example.org.")
    assert [item["name"] for item in named.json()] == ["example.org"]
    assert (await net.send("GET", ZONES, query="scope=PRIVATE")).json() == []
    elsewhere = await net.send("GET", ZONES, query=f"compartmentId={OTHER_COMPARTMENT}")
    assert elsewhere.json() == []
    sorted_ = await net.send("GET", ZONES, query="sortBy=name")
    assert sorted_.status_code == 400


async def test_a_zone_takes_tags_and_refuses_what_is_not_built(net: Api, switched: None) -> None:
    doc = await make_zone(net)
    tagged = await net.send("PUT", f"{ZONES}/{doc['id']}", {"freeformTags": {"owner": "ops"}})
    assert tagged.status_code == 200
    got = (await net.send("GET", f"{ZONES}/{doc['id']}")).json()
    assert got["freeformTags"] == {"owner": "ops"}
    for body, sentence in [
        ({"resolutionMode": "PASSTHRU"}, "Resolution modes other than MANAGED"),
        ({"dnssecState": "ENABLED"}, "DNSSEC is not built"),
        ({"externalMasters": [{"address": "192.0.2.1"}]}, "Views, external masters"),
    ]:
        response = await net.send("PUT", f"{ZONES}/{doc['id']}", body)
        assert response.status_code == 400
        assert sentence in response.json()["message"]


async def test_a_zone_moves_and_is_deleted(net: Api, switched: None) -> None:
    doc = await make_zone(net)
    moved = await net.send(
        "POST",
        f"{ZONES}/{doc['id']}/actions/changeCompartment",
        {"compartmentId": OTHER_COMPARTMENT},
    )
    assert moved.status_code == 204
    got = (await net.send("GET", f"{ZONES}/{doc['id']}")).json()
    assert got["compartmentId"] == OTHER_COMPARTMENT
    missing = await net.send("POST", f"{ZONES}/{doc['id']}/actions/changeCompartment", {})
    assert missing.status_code == 400
    gone = await net.send("DELETE", f"{ZONES}/{doc['id']}")
    assert gone.status_code == 204
    assert (await net.send("GET", f"{ZONES}/{doc['id']}")).status_code == 404


async def test_a_deleted_zone_takes_its_records_with_it(net: Api, switched: None) -> None:
    doc = await make_zone(net)
    record = {"domain": "www.example.com", "rtype": "A", "rdata": "192.0.2.1", "ttl": 300}
    added = await net.send(
        "PATCH", f"{ZONES}/{doc['id']}/records", {"items": [{**record, "operation": "ADD"}]}
    )
    assert added.status_code == 200
    assert (await net.send("DELETE", f"{ZONES}/{doc['id']}")).status_code == 204
    await make_zone(net)
    records = await net.send("GET", f"{ZONES}/example.com/records")
    assert records.json() == {"items": []}


async def test_a_zone_file_and_its_export_are_refused_by_name(net: Api, switched: None) -> None:
    doc = await make_zone(net)
    export = await net.send("GET", f"{ZONES}/{doc['id']}/content")
    assert export.status_code == 400
    assert "Zone file export is not built in this server." in export.json()["message"]
    created = await net.send(
        "POST", f"{DNS}/actions/createZoneFromZoneFile", {"name": "example.net"}
    )
    assert created.status_code == 400
    assert "Creating a zone from a zone file is not built" in created.json()["message"]


async def test_the_zones_are_read_from_the_rows_for_our_dns_server(
    net: Api, switched: None, oracle_app: FastAPI
) -> None:
    await make_zone(net)
    async with oracle_app.state.sessions.begin() as session:
        zones = await oracle_dns.zones(session)
    (zone,) = zones
    assert zone.name == "example.com."
    assert zone.serial == 1
    assert (zone.name, TYPE_NS) in zone.rrsets
    soa_ttl, soa = zone.rrsets[(zone.name, TYPE_SOA)]
    assert soa[0].startswith("dns1.local. hostmaster.example.com. 1 ")


async def test_a_narrow_key_makes_only_zones_with_its_prefix(narrow: Api, switched: None) -> None:
    refused = await narrow.send("POST", ZONES, zone_body("example.com"))
    assert refused.status_code == 404
    made = await narrow.send("POST", ZONES, zone_body("app-example.com"))
    assert made.status_code == 201


async def test_a_narrow_key_cannot_see_or_change_other_zones(
    narrow: Api, net: Api, switched: None
) -> None:
    hidden = await make_zone(net, "example.com")
    assert (await narrow.send("GET", f"{ZONES}/{hidden['id']}")).status_code == 404
    assert (await narrow.send("GET", ZONES)).json() == []
    assert (await narrow.send("DELETE", f"{ZONES}/{hidden['id']}")).status_code == 404
    assert (await narrow.send("PUT", f"{ZONES}/{hidden['id']}", {})).status_code == 404


async def test_another_tenancy_does_not_see_a_zone(
    net: Api, other_net: Api, switched: None
) -> None:
    doc = await make_zone(net)
    assert (await other_net.send("GET", f"{ZONES}/{doc['id']}")).status_code == 404
    assert (await other_net.send("GET", ZONES)).json() == []


async def test_a_switched_off_dns_service_names_the_variable(net: Api, switched_off: None) -> None:
    response = await net.send("GET", ZONES)
    assert response.status_code == 400
    assert "ORACLE_NETWORK_DNS_ENABLED=true" in response.json()["message"]
