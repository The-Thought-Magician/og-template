"""DNS record sets of a zone through the HTTP door and the database: reads, full replacements, the
patch operations (ADD, REMOVE, PROHIBIT, REQUIRE), the serial of the zone, and every refusal. A
patch
that fails one check changes nothing. No cloud is called and no DNS packet is sent."""

import pytest
from fastapi import FastAPI

from app.cloud.network import oracle_dns
from app.cloud.network.oracle_dns import TYPE_NS

from .network_oracle_support import (  # noqa: F401 (the fixtures are used by name)
    ZONES,
    narrow,
    net,
    record,
    switched,
    zone_body,
)
from .topics_oracle_support import Api, oracle_app  # noqa: F401 (the fixture is used by name)


@pytest.fixture
async def zone(net: Api, switched: None) -> str:
    made = await net.send("POST", ZONES, zone_body("example.com"))
    assert made.status_code == 201
    return str(made.json()["id"])


def records(zone_id: str, *path: str) -> str:
    return "/".join([f"{ZONES}/{zone_id}/records", *path])


def ops(operation: str, *items: dict[str, object]) -> dict[str, object]:
    return {"items": [{**item, "operation": operation} for item in items]}


async def serial_of(api: Api, zone_id: str) -> int:
    return int((await api.send("GET", f"{ZONES}/{zone_id}")).json()["serial"])


async def test_an_added_record_is_read_and_the_serial_goes_up(net: Api, zone: str) -> None:
    before = await serial_of(net, zone)
    added = await net.send(
        "PATCH", records(zone), ops("ADD", record("www.example.com", "A", "192.0.2.1"))
    )
    assert added.status_code == 200
    (item,) = added.json()["items"]
    assert item["domain"] == "www.example.com."
    assert item["rtype"] == "A"
    assert item["ttl"] == 300
    assert item["rdata"] == "192.0.2.1"
    assert len(item["recordHash"]) == 32
    assert item["isProtected"] is False
    assert await serial_of(net, zone) == before + 1


async def test_the_record_is_answered_by_name_and_by_type(net: Api, zone: str) -> None:
    await net.send("PATCH", records(zone), ops("ADD", record("www.example.com", "A", "192.0.2.1")))
    domain = await net.send("GET", records(zone, "www.example.com"))
    assert domain.json()["items"][0]["rdata"] == "192.0.2.1"
    rrset = await net.send("GET", records(zone, "www.example.com", "A"))
    assert rrset.json()["items"][0]["rdata"] == "192.0.2.1"
    everything = await net.send("GET", records(zone))
    assert len(everything.json()["items"]) == 1


async def test_the_zone_source_of_our_dns_server_has_the_record(
    net: Api, zone: str, oracle_app: FastAPI
) -> None:
    await net.send("PATCH", records(zone), ops("ADD", record("www.example.com", "A", "192.0.2.1")))
    async with oracle_app.state.sessions.begin() as session:
        (found,) = await oracle_dns.zones(session)
    assert found.rrsets[("www.example.com.", 1)] == (300, ["192.0.2.1"])
    assert (found.name, TYPE_NS) in found.rrsets


async def test_a_second_value_joins_the_set_and_a_repeat_is_not_doubled(
    net: Api, zone: str
) -> None:
    await net.send("PATCH", records(zone), ops("ADD", record("www.example.com", "A", "192.0.2.1")))
    joined = await net.send(
        "PATCH", records(zone), ops("ADD", record("www.example.com", "A", "192.0.2.2"))
    )
    assert sorted(item["rdata"] for item in joined.json()["items"]) == ["192.0.2.1", "192.0.2.2"]
    again = await net.send(
        "PATCH", records(zone), ops("ADD", record("www.example.com", "A", "192.0.2.2"))
    )
    assert len(again.json()["items"]) == 2


async def test_remove_takes_one_value_then_the_last_takes_the_set(net: Api, zone: str) -> None:
    await net.send(
        "PATCH",
        records(zone),
        ops(
            "ADD",
            record("www.example.com", "A", "192.0.2.1"),
            record("www.example.com", "A", "192.0.2.2"),
        ),
    )
    one = await net.send(
        "PATCH", records(zone), ops("REMOVE", record("www.example.com", "A", "192.0.2.1"))
    )
    assert [item["rdata"] for item in one.json()["items"]] == ["192.0.2.2"]
    last = await net.send(
        "PATCH", records(zone), ops("REMOVE", record("www.example.com", "A", "192.0.2.2"))
    )
    assert last.json()["items"] == []
    assert (await net.send("GET", records(zone, "www.example.com", "A"))).status_code == 404


async def test_require_and_prohibit_check_before_the_change(net: Api, zone: str) -> None:
    await net.send("PATCH", records(zone), ops("ADD", record("www.example.com", "A", "192.0.2.1")))
    present = await net.send(
        "PATCH", records(zone), ops("REQUIRE", record("www.example.com", "A", "192.0.2.1"))
    )
    assert present.status_code == 200
    missing = await net.send(
        "PATCH", records(zone), ops("REQUIRE", record("mail.example.com", "A", "192.0.2.9"))
    )
    assert missing.status_code == 409
    assert "required record is missing" in missing.json()["message"]
    prohibited = await net.send(
        "PATCH", records(zone), ops("PROHIBIT", record("www.example.com", "A", "192.0.2.1"))
    )
    assert prohibited.status_code == 409
    assert "prohibited record is present" in prohibited.json()["message"]
    no_value = {"items": [{"domain": "www.example.com", "rtype": "A", "operation": "PROHIBIT"}]}
    any_value = await net.send("PATCH", records(zone), no_value)
    assert any_value.status_code == 409
    assert "prohibited record is present" in any_value.json()["message"]
    free = await net.send(
        "PATCH", records(zone), ops("PROHIBIT", record("mail.example.com", "A", "192.0.2.9"))
    )
    assert free.status_code == 200


async def test_one_failed_check_undoes_the_whole_patch(net: Api, zone: str) -> None:
    failed = await net.send(
        "PATCH",
        records(zone),
        {
            "items": [
                {**record("www.example.com", "A", "192.0.2.1"), "operation": "ADD"},
                {**record("mail.example.com", "A", "192.0.2.9"), "operation": "REQUIRE"},
            ]
        },
    )
    assert failed.status_code == 409
    assert (await net.send("GET", records(zone, "www.example.com", "A"))).status_code == 404


@pytest.mark.parametrize(
    ("items", "sentence"),
    [
        ({}, "The items must be a list"),
        ({"items": ["x"]}, "Each item must be an object."),
        (
            {
                "items": [
                    {
                        "domain": "www.example.com",
                        "rtype": "A",
                        "rdata": "192.0.2.1",
                        "ttl": 300,
                        "operation": "UPSERT",
                    }
                ]
            },
            "The operation must be ADD, REMOVE, PROHIBIT or REQUIRE.",
        ),
        (
            {
                "items": [
                    {"domain": "www.example.com", "rtype": "A", "ttl": 300, "operation": "ADD"}
                ]
            },
            "ADD and REMOVE need the rdata of the record.",
        ),
        (
            {
                "items": [
                    {
                        "domain": "www.example.com",
                        "rtype": "A",
                        "rdata": "192.0.2.1",
                        "operation": "ADD",
                    }
                ]
            },
            "The ttl of a record must be a whole number of seconds.",
        ),
        (
            {
                "items": [
                    {
                        "domain": "www.example.com",
                        "rtype": "A",
                        "rdata": "192.0.2.1",
                        "ttl": 2147483648,
                        "operation": "ADD",
                    }
                ]
            },
            "The ttl of a record must be a whole number of seconds.",
        ),
        (
            {
                "items": [
                    {
                        "domain": "www.example.com",
                        "rtype": "A",
                        "rdata": "192.0.2.1",
                        "ttl": True,
                        "operation": "ADD",
                    }
                ]
            },
            "The ttl of a record must be a whole number of seconds.",
        ),
        (
            {
                "items": [
                    {
                        "domain": "example.com",
                        "rtype": "NS",
                        "rdata": "ns.example.net.",
                        "ttl": 300,
                        "operation": "ADD",
                    }
                ]
            },
            "The NS and SOA records of the zone itself are written by the zone.",
        ),
        (
            {
                "items": [
                    {
                        "domain": "www.other.org",
                        "rtype": "A",
                        "rdata": "192.0.2.1",
                        "ttl": 300,
                        "operation": "ADD",
                    }
                ]
            },
            "The name of a record must be inside its zone.",
        ),
        (
            {
                "items": [
                    {
                        "domain": "evilexample.com",
                        "rtype": "A",
                        "rdata": "192.0.2.1",
                        "ttl": 300,
                        "operation": "ADD",
                    }
                ]
            },
            "The name of a record must be inside its zone.",
        ),
        (
            {
                "items": [
                    {
                        "domain": "www.example.com",
                        "rtype": "NAPTR",
                        "rdata": "x",
                        "ttl": 300,
                        "operation": "ADD",
                    }
                ]
            },
            "The record type is not one our DNS server answers.",
        ),
        (
            {
                "items": [
                    {
                        "domain": "www.example.com",
                        "rtype": "SOA",
                        "rdata": "x",
                        "ttl": 300,
                        "operation": "ADD",
                    }
                ]
            },
            "SOA records are written by the zone itself",
        ),
    ],
)
async def test_a_bad_patch_is_refused_and_writes_nothing(
    net: Api, zone: str, items: dict[str, object], sentence: str
) -> None:
    response = await net.send("PATCH", records(zone), items)
    assert response.status_code == 400
    assert sentence in response.json()["message"]
    assert (await net.send("GET", records(zone))).json() == {"items": []}


async def test_a_value_the_dns_server_cannot_answer_is_refused(net: Api, zone: str) -> None:
    response = await net.send(
        "PATCH", records(zone), ops("ADD", record("www.example.com", "A", "not-an-ip"))
    )
    assert response.status_code == 400
    assert (await net.send("GET", records(zone))).json() == {"items": []}


async def test_a_patch_of_an_unknown_zone_is_not_found(net: Api, switched: None) -> None:
    response = await net.send(
        "PATCH",
        records("ocid1.dnszone.oc1..none"),
        ops("ADD", record("www.example.com", "A", "192.0.2.1")),
    )
    assert response.status_code == 404


async def test_a_domain_patch_names_only_its_own_name(net: Api, zone: str) -> None:
    await net.send("PATCH", records(zone), ops("ADD", record("www.example.com", "A", "192.0.2.1")))
    wrong = await net.send(
        "PATCH",
        records(zone, "www.example.com"),
        ops("ADD", record("mail.example.com", "A", "192.0.2.9")),
    )
    assert wrong.status_code == 400
    assert "must have the name of the path" in wrong.json()["message"]
    assert (await net.send("GET", records(zone, "mail.example.com"))).status_code == 404
    right = await net.send(
        "PATCH",
        records(zone, "www.example.com"),
        ops("ADD", record("www.example.com", "A", "192.0.2.2")),
    )
    assert right.status_code == 200


async def test_an_rrset_patch_names_only_its_own_type(net: Api, zone: str) -> None:
    await net.send("PATCH", records(zone), ops("ADD", record("www.example.com", "A", "192.0.2.1")))
    wrong = await net.send(
        "PATCH",
        records(zone, "www.example.com", "A"),
        ops("ADD", record("www.example.com", "AAAA", "2001:db8::1")),
    )
    assert wrong.status_code == 400
    assert "must have the type of the path" in wrong.json()["message"]
    assert (await net.send("GET", records(zone, "www.example.com", "AAAA"))).status_code == 404
    bare = await net.send(
        "PATCH",
        records(zone, "www.example.com", "A"),
        {"items": [{"rdata": "192.0.2.3", "ttl": 300, "operation": "ADD"}]},
    )
    assert bare.status_code == 200
    assert len(bare.json()["items"]) == 2


async def test_a_zone_replacement_keeps_only_what_it_sends(net: Api, zone: str) -> None:
    await net.send("PATCH", records(zone), ops("ADD", record("mail.example.com", "A", "192.0.2.9")))
    before = await serial_of(net, zone)
    replaced = await net.send(
        "PUT",
        records(zone),
        {
            "items": [
                record("www.example.com", "A", "192.0.2.2", 60),
                record("www.example.com", "A", "192.0.2.3", 60),
            ]
        },
    )
    assert replaced.status_code == 200
    assert len(replaced.json()["items"]) == 2
    assert {item["ttl"] for item in replaced.json()["items"]} == {60}
    assert (await net.send("GET", records(zone, "mail.example.com"))).status_code == 404
    assert await serial_of(net, zone) == before + 1


@pytest.mark.parametrize(
    ("body", "sentence"),
    [
        ({"items": "x"}, "The items must be a list"),
        (
            {
                "items": [
                    record("www.example.com", "A", "192.0.2.1", 60),
                    record("www.example.com", "A", "192.0.2.2", 120),
                ]
            },
            "Every record of one set needs the same ttl.",
        ),
        (
            {"items": [record("example.com", "NS", "ns.example.net.")]},
            "The NS and SOA records of the zone itself are written by the zone.",
        ),
    ],
)
async def test_a_zone_replacement_refuses_a_bad_set(
    net: Api, zone: str, body: dict[str, object], sentence: str
) -> None:
    response = await net.send("PUT", records(zone), body)
    assert response.status_code == 400
    assert sentence in response.json()["message"]


async def test_a_domain_replacement_takes_only_its_own_name(net: Api, zone: str) -> None:
    await net.send("PATCH", records(zone), ops("ADD", record("mail.example.com", "A", "192.0.2.9")))
    replaced = await net.send(
        "PUT",
        records(zone, "www.example.com"),
        {"items": [record("www.example.com", "A", "192.0.2.2")]},
    )
    assert replaced.status_code == 200
    assert [item["domain"] for item in replaced.json()["items"]] == ["www.example.com."]
    mail = await net.send("GET", records(zone, "mail.example.com"))
    assert len(mail.json()["items"]) == 1
    wrong = await net.send(
        "PUT",
        records(zone, "www.example.com"),
        {"items": [record("mail.example.com", "A", "192.0.2.5")]},
    )
    assert wrong.status_code == 400
    assert "must have the name of the path" in wrong.json()["message"]


async def test_an_rrset_replacement_takes_only_its_own_type(net: Api, zone: str) -> None:
    await net.send("PATCH", records(zone), ops("ADD", record("www.example.com", "A", "192.0.2.1")))
    replaced = await net.send(
        "PUT",
        records(zone, "www.example.com", "A"),
        {"items": [record("www.example.com", "A", "192.0.2.7")]},
    )
    assert replaced.status_code == 200
    assert [item["rdata"] for item in replaced.json()["items"]] == ["192.0.2.7"]
    wrong = await net.send(
        "PUT",
        records(zone, "www.example.com", "A"),
        {"items": [record("www.example.com", "AAAA", "2001:db8::1")]},
    )
    assert wrong.status_code == 400
    assert "must have the type of the path" in wrong.json()["message"]


async def test_the_reads_refuse_names_outside_the_zone_and_unknown_sets(
    net: Api, zone: str
) -> None:
    outside = await net.send("GET", records(zone, "www.other.org"))
    assert outside.status_code == 400
    assert (await net.send("GET", records(zone, "nope.example.com"))).status_code == 404
    assert (await net.send("GET", records(zone, "nope.example.com", "A"))).status_code == 404
    bad = await net.send("GET", records(zone, "www.example.com", "NAPTR"))
    assert bad.status_code == 400
    assert "not one our DNS server answers" in bad.json()["message"]


async def test_a_domain_and_an_rrset_are_deleted_once(net: Api, zone: str) -> None:
    await net.send("PATCH", records(zone), ops("ADD", record("www.example.com", "A", "192.0.2.1")))
    await net.send("PATCH", records(zone), ops("ADD", record("mail.example.com", "A", "192.0.2.9")))
    rrset = await net.send("DELETE", records(zone, "www.example.com", "A"))
    assert rrset.status_code == 204
    assert (await net.send("DELETE", records(zone, "www.example.com", "A"))).status_code == 404
    domain = await net.send("DELETE", records(zone, "mail.example.com"))
    assert domain.status_code == 204
    assert (await net.send("DELETE", records(zone, "mail.example.com"))).status_code == 404
    assert (await net.send("GET", records(zone))).json() == {"items": []}


async def test_a_narrow_key_cannot_change_another_zone(narrow: Api, net: Api, zone: str) -> None:
    response = await narrow.send(
        "PATCH", records(zone), ops("ADD", record("www.example.com", "A", "192.0.2.1"))
    )
    assert response.status_code == 404
    assert (await narrow.send("GET", records(zone))).status_code == 404
