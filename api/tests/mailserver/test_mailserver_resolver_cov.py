"""The DNS client's refusals and its queries (app/mailserver/resolver.py). The queries go over a
real UDP socket on 127.0.0.x to a small DNS server in a thread of the test, on a port the test picks
(the client's PORT is set to it). A server that is not running, or that stays silent, is passed
over; a server error is refused with its code; the async lookups return what the checks need."""

import ipaddress
import socket
import struct
import threading
from collections.abc import Callable, Iterator
from typing import NoReturn

import pytest

from app.mailserver import resolver
from app.mailserver.resolver import Record

Answer = Callable[[bytes], bytes | None]
Start = Callable[[str, Answer], "UdpDns"]


def _free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


class UdpDns:
    """A DNS server on one address and port. `answer` gets each query and returns the reply, or
    None to stay silent."""

    def __init__(self, address: str, port: int, answer: Answer) -> None:
        self.answer = answer
        self.sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.sock.bind((address, port))
        self.sock.settimeout(0.05)
        self.stopping = threading.Event()
        self.thread = threading.Thread(target=self._serve, daemon=True)
        self.thread.start()

    def _serve(self) -> None:
        while not self.stopping.is_set():
            try:
                request, peer = self.sock.recvfrom(4096)
            except TimeoutError:
                continue
            except OSError:
                return
            reply = self.answer(request)
            if reply is not None:
                self.sock.sendto(reply, peer)

    def close(self) -> None:
        self.stopping.set()
        self.thread.join(2)
        self.sock.close()


@pytest.fixture
def dns_at(monkeypatch: pytest.MonkeyPatch) -> Iterator[Start]:
    """Starts servers on 127.0.0.x at the port the client is pointed to; all are closed after."""
    port = _free_port()
    monkeypatch.setattr(resolver, "PORT", port)
    started: list[UdpDns] = []

    def start(address: str, answer: Answer) -> UdpDns:
        server = UdpDns(address, port, answer)
        started.append(server)
        return server

    yield start
    for server in started:
        server.close()


def _zone(records: dict[tuple[str, int], list[bytes]], rcode: int = 0) -> Callable[[bytes], bytes]:
    """A server's answer from a table of (name, type) to the record data of each answer."""

    def answer(request: bytes) -> bytes:
        name, offset = resolver.read_name(request, 12)
        qtype = struct.unpack(">H", request[offset : offset + 2])[0]
        datas = records.get((name, qtype), [])
        head = request[:2] + struct.pack(">HHHHH", 0x8180 | rcode, 1, len(datas), 0, 0)
        body = b"".join(
            b"\xc0\x0c" + struct.pack(">HHIH", qtype, 1, 60, len(data)) + data for data in datas
        )
        return head + request[12 : offset + 4] + body

    return answer


def _name(name: str) -> bytes:
    return b"".join(bytes([len(part)]) + part.encode() for part in name.split(".")) + b"\x00"


def _txt(text: str) -> bytes:
    return bytes([len(text)]) + text.encode()


def _mx(preference: int, host: str) -> bytes:
    return struct.pack(">H", preference) + _name(host)


def _question_and_answers(qid: int, name: str, rtype: int, records: list[bytes]) -> bytes:
    head = struct.pack(">HHHHHH", qid, 0x8180, 1, len(records), 0, 0)
    body = b"".join(
        b"\xc0\x0c" + struct.pack(">HHIH", rtype, 1, 60, len(data)) + data for data in records
    )
    return head + _name(name) + struct.pack(">HH", rtype, 1) + body


def test_a_name_read_past_the_end_of_the_answer_is_cut_short() -> None:
    with pytest.raises(resolver.DnsError, match="cut short"):
        resolver.read_name(b"", 0)
    with pytest.raises(resolver.DnsError, match="cut short"):
        resolver.read_name(b"\x05ab", 0)


def test_a_label_over_63_bytes_is_refused() -> None:
    with pytest.raises(resolver.DnsError, match="too long or cut short"):
        resolver.read_name(b"\x40" + b"a" * 64 + b"\x00", 0)


def test_a_pointer_cut_short_is_refused() -> None:
    with pytest.raises(resolver.DnsError, match="loops or is cut short"):
        resolver.read_name(b"\xc0", 0)


def test_a_record_longer_than_its_answer_is_cut_short() -> None:
    response = _question_and_answers(5, "example.com", 16, [])
    response = response[:6] + b"\x00\x01" + response[8:]  # one answer, though none is there
    response += b"\xc0\x0c" + struct.pack(">HHIH", 16, 1, 60, 50) + b"abc"
    with pytest.raises(resolver.DnsError, match="a record is cut short"):
        resolver.parse(response, 5, "TXT")


def test_an_mx_record_shorter_than_its_preference_is_cut_short() -> None:
    response = _question_and_answers(6, "example.com", 15, [b"\x00"])
    with pytest.raises(resolver.DnsError, match="an MX record is cut short"):
        resolver.parse(response, 6, "MX")


def test_an_answer_cut_short_before_its_header_is_refused() -> None:
    response = _question_and_answers(7, "example.com", 16, [])
    response = response[:6] + b"\x00\x01" + response[8:] + b"\xc0\x0c\x00\x10"
    with pytest.raises(resolver.DnsError, match="a record header is cut short"):
        resolver.parse(response, 7, "TXT")


def test_an_answer_of_another_type_is_left_out() -> None:
    response = _question_and_answers(8, "example.com", 5, [b"\x01x"])
    assert resolver.parse(response, 8, "TXT") == (0, [])


def test_query_returns_the_records_of_the_asked_type(dns_at: Start) -> None:
    dns_at("127.0.0.1", _zone({("example.com", 16): [_txt("v=spf1 -all")]}))
    client = resolver.Resolver(["127.0.0.1"], timeout=2)
    assert client.query("example.com", "TXT") == [Record("TXT", "v=spf1 -all")]


def test_a_name_that_does_not_exist_is_an_empty_answer(dns_at: Start) -> None:
    dns_at("127.0.0.1", _zone({}, rcode=3))
    client = resolver.Resolver(["127.0.0.1"], timeout=2)
    assert client.query("missing.example.com", "TXT") == []


def test_a_server_error_is_refused_with_its_code(dns_at: Start) -> None:
    dns_at("127.0.0.1", _zone({}, rcode=2))
    client = resolver.Resolver(["127.0.0.1"], timeout=2)
    with pytest.raises(resolver.DnsError, match="the server answered with code 2"):
        client.query("example.com", "TXT")


def test_a_silent_server_is_passed_over_for_the_next_one(dns_at: Start) -> None:
    dns_at("127.0.0.1", _zone({("example.com", 16): [_txt("v=spf1")]}))
    client = resolver.Resolver(["127.0.0.9", "127.0.0.1"], timeout=0.3)
    assert client.query("example.com", "TXT") == [Record("TXT", "v=spf1")]


def test_a_server_with_a_wrong_answer_id_is_passed_over(dns_at: Start) -> None:
    zone = _zone({("example.com", 16): [_txt("v=spf1")]})

    def wrong_id(request: bytes) -> bytes | None:
        reply = zone(request)
        return b"\xff\xff" + reply[2:]

    dns_at("127.0.0.2", wrong_id)
    dns_at("127.0.0.1", zone)
    client = resolver.Resolver(["127.0.0.2", "127.0.0.1"], timeout=2)
    assert client.query("example.com", "TXT") == [Record("TXT", "v=spf1")]


def test_when_every_server_fails_the_last_error_is_raised(dns_at: Start) -> None:
    dns_at("127.0.0.1", _zone({}, rcode=2))
    client = resolver.Resolver(["127.0.0.9", "127.0.0.1"], timeout=0.3)
    with pytest.raises(resolver.DnsError, match="code 2"):
        client.query("example.com", "TXT")


def test_a_silent_server_alone_is_a_temporary_error() -> None:
    client = resolver.Resolver(["127.0.0.9"], timeout=0.3)
    with pytest.raises(resolver.DnsError):
        client.query("example.com", "TXT")


async def test_the_async_lookups_return_what_the_checks_need(dns_at: Start) -> None:
    dns_at(
        "127.0.0.1",
        _zone(
            {
                ("example.com", 16): [_txt("v=spf1 -all")],
                ("example.com", 15): [_mx(10, "mx.example.com")],
                ("mx.example.com", 1): [bytes([192, 0, 2, 25])],
                ("mx.example.com", 28): [bytes(15) + b"\x01"],
                ("1.2.0.192.in-addr.arpa", 12): [_name("mx.example.com")],
            }
        ),
    )
    client = resolver.Resolver(["127.0.0.1"], timeout=2)
    assert await client.txt("example.com") == ["v=spf1 -all"]
    assert await client.mx("example.com") == [(10, "mx.example.com")]
    assert await client.addresses("mx.example.com") == [
        ipaddress.ip_address("192.0.2.25"),
        ipaddress.ip_address("::1"),
    ]
    assert await client.ptr("192.0.2.1") == ["mx.example.com"]


def test_servers_from_a_resolv_conf_that_cannot_be_read_is_empty(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def unreadable(*args: object, **kwargs: object) -> NoReturn:
        raise OSError("no such file")

    monkeypatch.setattr(resolver, "open", unreadable, raising=False)
    assert resolver.servers_from("") == []
