"""Our DNS server against RFC 1035 (header, names, rcodes, TC), RFC 2308 (NXDOMAIN, NODATA, the
negative TTL, empty non-terminals), RFC 6891 (OPT in answers, BADVERS, FORMERR for a malformed OPT,
the 512-byte UDP limit) and RFC 8482 (one HINFO answer for ANY). Packets are built by hand here, so
the tests do not depend on the code that reads them. Nothing is run over a socket, and no other
server is asked. The zone is made in the test; the ACME answers are cleared after each test."""

import asyncio
import socket
import struct
from collections.abc import Iterator

import pytest

from app.cloud.network import acme, dns_server
from app.cloud.network.google_dns_data import name_wire

ZONE = "example.test."
FLAG_AA, FLAG_TC, FLAG_RA = 0x0400, 0x0200, 0x0080
OPT_PLAIN = b"\x00" + struct.pack("!HHIH", 41, 512, 0, 0)


def zone() -> dns_server.Zone:
    made = dns_server.Zone(name=ZONE, serial=1, nameservers=["ns1.example.test."])
    made.rrsets[(ZONE, 6)] = (
        21600,
        ["ns1.example.test. hostmaster.example.test. 1 21600 3600 259200 300"],
    )
    made.rrsets[(ZONE, 2)] = (21600, ["ns1.example.test."])
    made.rrsets[("www.example.test.", 1)] = (300, ["192.0.2.1"])
    made.rrsets[("deep.a.example.test.", 16)] = (300, ['"hello"'])
    made.rrsets[("*.wild.example.test.", 1)] = (300, ["192.0.2.9"])
    made.rrsets[("big.example.test.", 16)] = (300, ['"' + "x" * 200 + '"'] * 5)
    return made


@pytest.fixture
def zones() -> Iterator[list[dns_server.Zone]]:
    yield [zone()]
    acme.ANSWERS.dns.clear()


def labels(name: str) -> bytes:
    return (
        b"".join(bytes([len(part)]) + part.encode() for part in name.rstrip(".").split(".") if part)
        + b"\x00"
    )


def query(
    name: str,
    qtype: int,
    *,
    qid: int = 0x1234,
    rd: bool = False,
    opcode: int = 0,
    qclass: int = 1,
    qdcount: int = 1,
    arcount: int = 0,
    tail: bytes = b"",
    raw_name: bytes | None = None,
) -> bytes:  # noqa: E501
    flags = (opcode << 11) | (0x0100 if rd else 0)
    head = struct.pack("!HHHHHH", qid, flags, qdcount, 0, 0, arcount)
    question = (raw_name if raw_name is not None else labels(name)) + struct.pack(
        "!HH", qtype, qclass
    )
    return head + question + tail


def opt(version: int = 0, options: bytes = b"") -> bytes:
    return b"\x00" + struct.pack("!HHIH", 41, 4096, version << 16, len(options)) + options


def flags_of(reply: bytes) -> int:
    return struct.unpack_from("!H", reply, 2)[0]


def counts_of(reply: bytes) -> tuple[int, int, int, int]:
    return struct.unpack_from("!HHHH", reply, 4)


def rcode_of(reply: bytes) -> int:
    return flags_of(reply) & 0x0F


def answer(packet: bytes, zones_: list[dns_server.Zone], **kwargs: bool) -> bytes:
    return dns_server.answer(packet, zones_, **kwargs)


# RFC 1035 4.1.1: the header of an answer is a response, authoritative for its zone, and never
# says it recurses, because this server does not.
def test_an_answer_is_authoritative_and_copies_rd(zones: list[dns_server.Zone]) -> None:
    reply = answer(query("www.example.test.", 1, rd=True), zones)
    assert flags_of(reply) & 0x8000
    assert flags_of(reply) & FLAG_AA
    assert flags_of(reply) & 0x0100, "RD is copied from the query"
    assert not flags_of(reply) & FLAG_RA, "no recursion is offered"
    assert counts_of(reply) == (1, 1, 0, 0)
    assert reply[-4:] == bytes([192, 0, 2, 1])


def test_a_name_is_read_without_case(zones: list[dns_server.Zone]) -> None:
    reply = answer(query("WWW.Example.Test.", 1), zones)
    assert rcode_of(reply) == 0 and counts_of(reply)[1] == 1


def test_a_wildcard_answers_one_label_below_it(zones: list[dns_server.Zone]) -> None:
    reply = answer(query("x.wild.example.test.", 1), zones)
    assert rcode_of(reply) == 0 and counts_of(reply)[1] == 1
    assert reply[-4:] == bytes([192, 0, 2, 9])


# RFC 1035 4.1.1: RCODE 3 is a name error; RFC 2308 2.1 and 3 add the zone's SOA to the authority
# section, and its TTL is the lower of the SOA's TTL and its MINIMUM field (here 300, not 21600).
def test_nxdomain_has_the_soa_with_the_negative_ttl(zones: list[dns_server.Zone]) -> None:
    reply = answer(query("nope.example.test.", 1), zones)
    assert rcode_of(reply) == 3
    assert counts_of(reply) == (1, 0, 1, 0)
    owner = name_wire(ZONE)
    at = reply.index(owner, 12 + len(labels("nope.example.test.")) + 4)
    _type, _klass, ttl, _length = struct.unpack_from("!HHIH", reply, at + len(owner))
    assert ttl == 300


# RFC 2308 2.2: a name that exists with other records below it is NODATA, not NXDOMAIN, and the
# answer has no records and the SOA.
def test_an_empty_non_terminal_is_nodata(zones: list[dns_server.Zone]) -> None:
    reply = answer(query("a.example.test.", 1), zones)
    assert rcode_of(reply) == 0
    assert counts_of(reply) == (1, 0, 1, 0)


def test_a_name_with_no_such_type_is_nodata(zones: list[dns_server.Zone]) -> None:
    reply = answer(query("www.example.test.", 16), zones)
    assert rcode_of(reply) == 0 and counts_of(reply)[1] == 0 and counts_of(reply)[2] == 1


# RFC 8482: ANY gets one HINFO record with CPU "RFC8482", so a small query gets a small answer.
def test_any_gets_one_hinfo_record(zones: list[dns_server.Zone]) -> None:
    reply = answer(query("big.example.test.", 255), zones, over_udp=False)
    assert counts_of(reply)[1] == 1
    assert b"\x07RFC8482\x00" in reply
    assert len(reply) < 200


# RFC 1035 4.1.1: QDCOUNT is one here; other counts are FORMERR, and an opcode we do not run is
# NOTIMP (RCODE 4).
def test_a_question_count_other_than_one_is_formerr(zones: list[dns_server.Zone]) -> None:
    assert rcode_of(answer(query("www.example.test.", 1, qdcount=2), zones)) == 1


def test_an_unknown_opcode_is_notimp(zones: list[dns_server.Zone]) -> None:
    assert rcode_of(answer(query("www.example.test.", 1, opcode=2), zones)) == 4


# RFC 1035 3.1 and 4.1.4: a label length octet with the top two bits 01 or 10 is not supported.
def test_a_reserved_label_type_is_formerr(zones: list[dns_server.Zone]) -> None:
    packet = query("x", 1, raw_name=b"\x40abc\x00")
    assert rcode_of(answer(packet, zones)) == 1


# RFC 1035 2.3.4: a name is at most 255 octets on the wire.
def test_a_name_longer_than_255_octets_is_formerr(zones: list[dns_server.Zone]) -> None:
    long = b"".join(b"\x3f" + b"a" * 63 for _ in range(5)) + b"\x00"
    assert rcode_of(answer(query("x", 1, raw_name=long), zones)) == 1


def test_a_packet_too_short_to_read_gets_no_reply(zones: list[dns_server.Zone]) -> None:
    assert answer(b"\x00\x01\x00", zones) == b""


def test_a_response_packet_is_not_answered(zones: list[dns_server.Zone]) -> None:
    packet = bytearray(query("www.example.test.", 1))
    packet[2] |= 0x80
    assert answer(bytes(packet), zones) == b""


# RFC 1035 4.1.1 and 3.2.2 (class): a name outside our zones, or another class, is refused with
# the AA bit clear. Nothing else is answered, so the server is not an open resolver.
def test_a_name_outside_our_zones_is_refused_and_not_authoritative(
    zones: list[dns_server.Zone],
) -> None:
    reply = answer(query("example.org.", 1, rd=True), zones)
    assert rcode_of(reply) == 5
    assert not flags_of(reply) & FLAG_AA
    assert counts_of(reply) == (1, 0, 0, 0)


def test_another_class_is_refused(zones: list[dns_server.Zone]) -> None:
    assert rcode_of(answer(query("www.example.test.", 1, qclass=3), zones)) == 5


# RFC 6891 7: an OPT record in the query gets one in the answer; without one, none is sent.
def test_an_answer_carries_an_opt_record_when_the_query_has_one(
    zones: list[dns_server.Zone],
) -> None:
    reply = answer(query("www.example.test.", 1, arcount=1, tail=opt()), zones)
    assert counts_of(reply)[3] == 1
    assert reply.endswith(OPT_PLAIN)


def test_an_answer_has_no_opt_record_when_the_query_has_none(zones: list[dns_server.Zone]) -> None:
    reply = answer(query("www.example.test.", 1), zones)
    assert counts_of(reply)[3] == 0
    assert not reply.endswith(OPT_PLAIN)


# RFC 6891 6.1.3: a version we do not run gets BADVERS (16), whose top eight bits go in the OPT
# record and whose low four bits are zero in the header, with no answer.
def test_an_unknown_edns_version_gets_badvers(zones: list[dns_server.Zone]) -> None:
    reply = answer(query("www.example.test.", 1, arcount=1, tail=opt(version=1)), zones)
    assert rcode_of(reply) == 0
    assert counts_of(reply) == (1, 0, 0, 1)
    assert reply.endswith(b"\x00" + struct.pack("!HHIH", 41, 512, 1 << 24, 0))


# RFC 6891 7: a malformed OPT gets FORMERR, and the reply still carries an OPT record.
def test_a_malformed_opt_gets_formerr_with_an_opt(zones: list[dns_server.Zone]) -> None:
    bad = b"\x00\x08\x00\x05"  # option 8 says five bytes, and none follow
    reply = answer(query("www.example.test.", 1, arcount=1, tail=opt(options=bad)), zones)
    assert rcode_of(reply) == 1
    assert counts_of(reply)[3] == 1


# RFC 6891 6.1.1: one OPT record per message. A second one is a broken message: FORMERR, no OPT.
def test_two_opt_records_get_formerr(zones: list[dns_server.Zone]) -> None:
    reply = answer(query("www.example.test.", 1, arcount=2, tail=opt() + opt()), zones)
    assert rcode_of(reply) == 1
    assert counts_of(reply)[3] == 0


# RFC 1035 4.2.1 and RFC 6891 6.2.3 and 7: over UDP an answer stays at 512 bytes. One too big is
# cut to the header, the question and the OPT record, with TC set. Over TCP it is whole.
def test_an_udp_answer_too_big_is_truncated_with_the_opt_record(
    zones: list[dns_server.Zone],
) -> None:
    packet = query(
        "big.example.test.", 16, arcount=1, tail=opt(options=b"\x00\x0a\x00\x00")
    )  # a well-formed option; the query advertises 4096
    reply = answer(packet, zones)
    assert flags_of(reply) & FLAG_TC
    assert counts_of(reply) == (1, 0, 0, 1)
    assert len(reply) <= 512
    assert reply.endswith(OPT_PLAIN)


def test_a_tcp_answer_too_big_for_udp_is_whole(zones: list[dns_server.Zone]) -> None:
    reply = answer(query("big.example.test.", 16), zones, over_udp=False)
    assert not flags_of(reply) & FLAG_TC
    assert counts_of(reply)[1] == 5
    assert len(reply) > 512


# The dns-01 answers of ACME orders are served only for names in a zone we hold (RFC 1035 3.3.1
# and the zone rule above). A name outside the zones is refused, even with an answer waiting.
def test_an_acme_answer_is_served_in_our_zone_only(zones: list[dns_server.Zone]) -> None:
    acme.ANSWERS.dns["_acme-challenge.www.example.test"] = ["token-value"]
    reply = answer(query("_acme-challenge.www.example.test.", 16), zones)
    assert rcode_of(reply) == 0
    assert b"token-value" in reply
    acme.ANSWERS.dns["_acme-challenge.www.example.org"] = ["other"]
    outside = answer(query("_acme-challenge.www.example.org.", 16), zones)
    assert rcode_of(outside) == 5
    assert b"other" not in outside


def _free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


class _Client(asyncio.DatagramProtocol):
    def __init__(self, replies: asyncio.Queue[bytes]) -> None:
        self.replies = replies

    def datagram_received(self, data: bytes, addr: object) -> None:
        self.replies.put_nowait(data)


async def _udp(port: int, packets: list[bytes]) -> list[bytes]:
    """Sends each packet over UDP and returns the replies that come back, in order."""
    replies: asyncio.Queue[bytes] = asyncio.Queue()
    loop = asyncio.get_running_loop()
    transport, _ = await loop.create_datagram_endpoint(
        lambda: _Client(replies), remote_addr=("127.0.0.1", port)
    )
    try:
        out: list[bytes] = []
        for packet in packets:
            transport.sendto(packet)
            out.append(await asyncio.wait_for(replies.get(), 5))
        return out
    finally:
        transport.close()


async def test_the_listeners_answer_over_udp_and_tcp_until_stopped(
    zones: list[dns_server.Zone],
) -> None:
    port = _free_port()
    server = dns_server.Server("127.0.0.1", port)
    server.refresh(zones)
    await server.start()
    try:
        ask = query("www.example.test.", 1)
        first, second = await _udp(port, [ask, ask])
        assert rcode_of(first) == 0 and rcode_of(second) == 0

        reader, writer = await asyncio.open_connection("127.0.0.1", port)
        try:
            for packet in (ask, acme_response(), ask):
                writer.write(struct.pack("!H", len(packet)) + packet)
            await writer.drain()
            replies = []
            for _ in range(2):
                size = struct.unpack("!H", await reader.readexactly(2))[0]
                replies.append(await reader.readexactly(size))
            assert [rcode_of(reply) for reply in replies] == [0, 0]
        finally:
            writer.close()
    finally:
        await server.stop()


async def test_stopping_a_listener_that_never_started_does_nothing() -> None:
    await dns_server.Server("127.0.0.1", _free_port()).stop()


def acme_response() -> bytes:
    """A packet that is a response, which the server never answers."""
    return struct.pack("!HHHHHH", 0x4321, 0x8000, 0, 0, 0, 0)


def test_the_listener_is_refused_for_another_address() -> None:
    with pytest.raises(ValueError, match="127.0.0.1 only"):
        dns_server.Server("10.0.0.1", 53)


def _head(qdcount: int = 1, arcount: int = 0) -> bytes:
    return struct.pack("!HHHHHH", 0x1111, 0x0100, qdcount, 0, 0, arcount)


ROOT_QUESTION = b"\x00\x00\x01\x00\x01"


@pytest.mark.parametrize(
    "packet",
    [
        _head(),  # no name at all
        _head() + b"\xc0",  # a pointer cut short
        _head() + b"\xc0\x0c",  # a pointer to itself, followed until the limit
        _head() + b"\x80",  # a label type that is not defined
        _head() + b"\x05ab",  # a label longer than the packet
        _head() + b"\x00",  # a question with no type or class
        _head(arcount=1) + ROOT_QUESTION + b"\x00\x00\x29",  # an OPT record cut short
        _head(arcount=1) + ROOT_QUESTION + b"\x00" + struct.pack("!HHIH", 41, 512, 0, 5),
        _head(arcount=1)
        + ROOT_QUESTION
        + b"\x00"
        + struct.pack("!HHIH", 41, 512, 0, 2)
        + b"\x00\x0a",
        _head(arcount=1) + ROOT_QUESTION + b"\x01x\x00" + struct.pack("!HHIH", 41, 512, 0, 0),
        _head(arcount=2) + ROOT_QUESTION + (b"\x00" + struct.pack("!HHIH", 41, 512, 0, 0)) * 2,
    ],
)
def test_a_packet_that_cannot_be_read_is_formerr(
    packet: bytes, zones: list[dns_server.Zone]
) -> None:
    assert rcode_of(answer(packet, zones)) == 1


def test_a_name_pointer_to_the_root_is_read(zones: list[dns_server.Zone]) -> None:
    opt = struct.pack("!HHIH", 41, 512, 0, 0)
    packet = _head(arcount=1) + ROOT_QUESTION + b"\xc0\x0c" + opt
    assert rcode_of(answer(packet, zones)) == 5, "the root is no zone of ours: refused"


def test_an_rrset_of_an_unknown_type_gives_no_record_to_any(
    zones: list[dns_server.Zone],
) -> None:
    zones[0].rrsets[("odd.example.test.", 65500)] = (300, ["whatever"])
    reply = answer(query("odd.example.test.", 255), zones)
    assert rcode_of(reply) == 0
    assert counts_of(reply)[1] == 0


def test_a_negative_answer_has_no_authority_without_a_soa(zones: list[dns_server.Zone]) -> None:
    bare = dns_server.Zone(name=ZONE, serial=1, nameservers=[])
    bare.rrsets[("www.example.test.", 1)] = (300, ["192.0.2.1"])
    reply = answer(query("nothing.example.test.", 1), [bare])
    assert rcode_of(reply) == 3
    assert counts_of(reply)[2] == 0


def test_an_acme_name_with_no_answer_waiting_is_nxdomain(zones: list[dns_server.Zone]) -> None:
    reply = answer(query("_acme-challenge.www.example.test.", 16), zones)
    assert rcode_of(reply) == 3


def test_a_response_received_over_udp_is_not_answered(zones: list[dns_server.Zone]) -> None:
    class Sink:
        def __init__(self) -> None:
            self.sent: list[bytes] = []

        def sendto(self, data: bytes, addr: object) -> None:
            self.sent.append(data)

    sink = Sink()
    protocol = dns_server._Udp(dns_server.Server("127.0.0.1", 53))
    protocol.connection_made(sink)
    protocol.datagram_received(acme_response(), ("127.0.0.1", 9))
    assert sink.sent == []


def test_an_additional_record_that_is_not_an_opt_is_skipped(zones: list[dns_server.Zone]) -> None:
    address = struct.pack("!HHIH", 1, 1, 60, 4) + bytes([192, 0, 2, 1])
    packet = _head(arcount=1) + ROOT_QUESTION + b"\x00" + address
    assert rcode_of(answer(packet, zones)) == 5, "the root is no zone of ours: refused"
