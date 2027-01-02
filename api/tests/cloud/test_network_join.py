"""Join tests of the network part: the merged routing, the proxy's host name match, the DNS answer
size over TCP, and the switches of the zone sources. Nothing here needs a database or a network."""

import struct

import pytest

from app.cloud import network
from app.cloud.network import dns_server, proxy
from app.cloud.network import google_dns_data as rdata


def _query(name: str, qtype: int) -> bytes:
    header = struct.pack("!HHHHHH", 0x1234, 0x0100, 1, 0, 0, 0)
    return header + rdata.name_wire(name) + struct.pack("!HH", qtype, 1)


def test_merge_keeps_every_part_and_refuses_a_shared_name() -> None:
    gateway = proxy.Config(gateways={"api1/prod": (proxy.Route("GET", "/x", proxy.Fixed(200)),)})
    listener = proxy.Config(listeners={"lb.example:80": (proxy.Rule(1, proxy.Fixed(200)),)})
    merged = proxy.merge(gateway, listener)
    assert set(merged.gateways) == {"api1/prod"}
    assert set(merged.listeners) == {"lb.example:80"}
    with pytest.raises(proxy.Clash):
        proxy.merge(gateway, proxy.Config(gateways={"api1/prod": ()}))
    with pytest.raises(proxy.Clash):
        proxy.merge(listener, proxy.Config(listeners={"lb.example:80": ()}))


def test_a_switched_off_part_routes_nothing() -> None:
    part = proxy.Config(
        gateways={"api1/prod": (proxy.Route("GET", "/x", proxy.Fixed(200)),)},
        listeners={"lb.example:80": (proxy.Rule(1, proxy.Fixed(200)),)},
    )
    kept = network._only(part, gateways=False, listeners=True)
    assert kept.gateways == {}
    assert set(kept.listeners) == {"lb.example:80"}


async def test_a_zone_source_answers_nothing_while_its_switch_is_off() -> None:
    async def boom(session: object) -> list[dns_server.Zone]:
        raise AssertionError("the source must not be read while its switch is off")

    source = network._switched_zones(boom, lambda: False)
    assert await source(None) == []  # type: ignore[arg-type]


def test_every_cloud_zone_source_is_registered_once() -> None:
    # The Google source is wrapped in place, and the three others are added after it.
    assert len(dns_server.SOURCES) == 4


async def test_host_names_match_rules_in_lower_case() -> None:
    sent: list[dict[str, object]] = []

    async def receive() -> dict[str, object]:
        return {"type": "http.request", "body": b"", "more_body": False}

    async def send(message: dict[str, object]) -> None:
        sent.append(message)

    rule = proxy.Rule(1, proxy.Fixed(200, b"ok"), hosts=("pets.example.com",))
    proxy.apply(proxy.Config(listeners={"pets.example.com:80": (rule,)}))
    try:
        app = proxy.asgi(local=True)
        scope = {
            "type": "http",
            "method": "GET",
            "path": "/",
            "query_string": b"",
            "headers": [(b"host", b"Pets.Example.com")],
        }
        await app(scope, receive, send)
    finally:
        proxy.apply(proxy.Config())
    assert sent[0]["status"] == 200


def test_a_tcp_answer_too_long_for_its_length_field_is_cut_with_tc_set() -> None:
    values = ['"' + "x" * 200 + '"' for _ in range(400)]
    zone = dns_server.Zone(
        name="example.test.",
        serial=1,
        nameservers=["ns.example.test."],
        rrsets={("a.example.test.", rdata.CODES["TXT"]): (60, values)},
    )
    query = _query("a.example.test.", rdata.CODES["TXT"])
    reply = dns_server.answer(query, [zone], over_udp=False)
    flags = struct.unpack("!H", reply[2:4])[0]
    assert flags & 0x0200  # TC
    assert struct.unpack("!H", reply[6:8])[0] == 0  # no answers kept
    assert len(reply) == len(query)


def test_a_small_tcp_answer_is_whole() -> None:
    zone = dns_server.Zone(
        name="example.test.",
        serial=1,
        nameservers=["ns.example.test."],
        rrsets={("a.example.test.", rdata.CODES["TXT"]): (60, ['"short"'])},
    )
    reply = dns_server.answer(_query("a.example.test.", rdata.CODES["TXT"]), [zone], over_udp=False)
    assert not struct.unpack("!H", reply[2:4])[0] & 0x0200
    assert struct.unpack("!H", reply[6:8])[0] == 1


def test_a_network_without_dns_keeps_no_server() -> None:
    assert network.Network().dns is None
