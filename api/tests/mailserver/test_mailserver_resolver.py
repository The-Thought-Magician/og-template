"""The DNS wire format in app/mailserver/resolver.py, with answers built in the test."""

import ipaddress
import struct

import pytest

from app.mailserver import resolver


def _answer(
    qid: int, name: str, rtype: int, rdata: bytes, *, rcode: int = 0, tc: bool = False
) -> bytes:
    flags = 0x8180 | rcode | (0x0200 if tc else 0)
    question = b"".join(bytes([len(p)]) + p.encode() for p in name.split(".")) + b"\x00"
    head = struct.pack(">HHHHHH", qid, flags, 1, 1, 0, 0)
    record = b"\xc0\x0c" + struct.pack(">HHIH", rtype, 1, 60, len(rdata)) + rdata
    return head + question + struct.pack(">HH", 1, 1) + record


def test_encode_query_has_one_question() -> None:
    packet = resolver.encode_query("example.com.", "TXT", 7)
    assert packet[:2] == b"\x00\x07"
    assert struct.unpack(">H", packet[4:6])[0] == 1
    assert packet.endswith(struct.pack(">HH", 16, 1))


def test_encode_query_refuses_long_labels() -> None:
    with pytest.raises(resolver.DnsError):
        resolver.encode_query("a" * 64 + ".com", "A", 1)


def test_txt_answer_joins_its_strings() -> None:
    body = b"\x06v=spf1" + b"\x07 -all x"
    code, records = resolver.parse(_answer(9, "example.com", 16, body), 9, "TXT")
    assert code == 0
    assert records[0].data == "v=spf1 -all x"


def test_mx_and_a_and_aaaa_answers() -> None:
    mx = struct.pack(">H", 10) + b"\x02mx\x07example\x03com\x00"
    _, records = resolver.parse(_answer(3, "example.com", 15, mx), 3, "MX")
    assert records[0].data == (10, "mx.example.com")
    _, records = resolver.parse(_answer(3, "mx.example.com", 1, bytes([192, 0, 2, 25])), 3, "A")
    assert records[0].data == ipaddress.ip_address("192.0.2.25")
    _, records = resolver.parse(_answer(3, "mx.example.com", 28, bytes(15) + b"\x01"), 3, "AAAA")
    assert records[0].data == ipaddress.ip_address("::1")


def test_ptr_answer_and_unknown_type_is_ignored() -> None:
    ptr = b"\x03bad\x07example\x03com\x00"
    _, records = resolver.parse(_answer(4, "1.2.0.192.in-addr.arpa", 12, ptr), 4, "PTR")
    assert records[0].data == "bad.example.com"
    _, records = resolver.parse(_answer(4, "example.com", 16, b"\x01x"), 4, "A")
    assert records == []


def test_wrong_id_truncated_and_short_answers_raise() -> None:
    with pytest.raises(resolver.DnsError):
        resolver.parse(_answer(1, "a.com", 16, b"\x01x"), 2, "TXT")
    with pytest.raises(resolver.DnsError):
        resolver.parse(_answer(1, "a.com", 16, b"\x01x", tc=True), 1, "TXT")
    with pytest.raises(resolver.DnsError):
        resolver.parse(b"\x00\x01", 1, "TXT")


def test_read_name_follows_pointers_and_refuses_loops() -> None:
    data = b"\x01a\x00" + b"\xc0\x00"
    assert resolver.read_name(data, 3) == ("a", 5)
    with pytest.raises(resolver.DnsError):
        resolver.read_name(b"\xc0\x00", 0)


def test_servers_from_text_and_empty_text() -> None:
    assert resolver.servers_from(" 192.0.2.1 , 192.0.2.2 ") == ["192.0.2.1", "192.0.2.2"]
    assert isinstance(resolver.servers_from(""), list)


def test_query_without_servers_raises() -> None:
    with pytest.raises(resolver.DnsError):
        resolver.Resolver([]).query("example.com", "TXT")
