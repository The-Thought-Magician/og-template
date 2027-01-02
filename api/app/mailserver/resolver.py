"""A small DNS client over UDP for the mail checks: TXT, MX, A, AAAA and PTR only.

The checks (SPF, DKIM, DMARC, ARC and MTA-STS) ask through the `Lookup` protocol, so tests can
pass a fake. An empty answer means no record or NXDOMAIN, which SPF counts as a void lookup.
A server error, a refusal or a truncated answer raises `DnsError`, which means "try later".
TCP fallback for truncated answers is not written here (not confirmed: how often the checks
need it in practice).
"""

import asyncio
import ipaddress
import secrets
import socket
import struct
from dataclasses import dataclass
from typing import Protocol

TYPES = {"A": 1, "MX": 15, "TXT": 16, "AAAA": 28, "PTR": 12}
PORT = 53
MAX_ANSWER = 4096


class DnsError(Exception):
    """The name cannot be checked now. Callers treat this as a temporary error."""


class Lookup(Protocol):
    """What the checks need from DNS. Each method returns an empty list when nothing is
    published."""

    async def txt(self, name: str) -> list[str]: ...

    async def mx(self, name: str) -> list[tuple[int, str]]: ...

    async def addresses(self, name: str) -> list[ipaddress.IPv4Address | ipaddress.IPv6Address]: ...

    async def ptr(self, ip: str) -> list[str]: ...


@dataclass(frozen=True)
class Record:
    rtype: str
    data: object


def encode_query(name: str, rtype: str, qid: int) -> bytes:
    """One question. A name from a mail (a From domain, a selector) may hold non-ASCII text, which
    is written in its ASCII form first, so that it cannot raise instead of giving an answer."""
    try:
        ascii_name = name.rstrip(".").encode("idna").decode("ascii")
    except UnicodeError as error:
        raise DnsError("the name cannot be written for DNS") from error
    labels = [part for part in ascii_name.split(".") if part]
    question = b""
    for label in labels:
        # The idna codec already refused an empty label or one over 63 bytes.
        raw = label.encode("ascii")
        question += bytes([len(raw)]) + raw
    question += b"\x00"
    header = struct.pack(">HHHHHH", qid, 0x0100, 1, 0, 0, 0)
    return header + question + struct.pack(">HH", TYPES[rtype], 1)


def read_name(data: bytes, offset: int) -> tuple[str, int]:
    """Read a name, following compression pointers. Returns the name and the offset after it."""
    labels: list[str] = []
    end: int | None = None
    hops = 0
    while True:
        if offset >= len(data):
            raise DnsError("the answer is cut short")
        length = data[offset]
        if length & 0xC0 == 0xC0:
            if offset + 1 >= len(data) or hops > 32:
                raise DnsError("a name pointer loops or is cut short")
            if end is None:
                end = offset + 2
            offset = ((length & 0x3F) << 8) | data[offset + 1]
            hops += 1
            continue
        if length == 0:
            offset += 1
            break
        if length > 63 or offset + 1 + length > len(data):
            raise DnsError("a label is too long or cut short")
        labels.append(data[offset + 1 : offset + 1 + length].decode("ascii", "replace"))
        offset += 1 + length
    return ".".join(labels), (end if end is not None else offset)


def _rdata(data: bytes, rtype: int, start: int, length: int) -> object | None:
    body = data[start : start + length]
    if len(body) != length:
        raise DnsError("a record is cut short")
    if rtype == TYPES["TXT"]:
        parts, pos = [], 0
        while pos < len(body):
            size = body[pos]
            parts.append(body[pos + 1 : pos + 1 + size].decode("utf-8", "replace"))
            pos += 1 + size
        return "".join(parts)
    if rtype == TYPES["MX"]:
        if length < 3:
            raise DnsError("an MX record is cut short")
        preference = struct.unpack(">H", body[:2])[0]
        return (preference, read_name(data, start + 2)[0])
    if rtype == TYPES["A"] and length == 4:
        return ipaddress.IPv4Address(body)
    if rtype == TYPES["AAAA"] and length == 16:
        return ipaddress.IPv6Address(body)
    if rtype == TYPES["PTR"]:
        return read_name(data, start)[0]
    return None


def parse(response: bytes, qid: int, rtype: str) -> tuple[int, list[Record]]:
    """Read one answer. Returns the response code and the records of the asked type."""
    if len(response) < 12:
        raise DnsError("the answer is too short")
    rid, flags, questions, answers, _, _ = struct.unpack(">HHHHHH", response[:12])
    if rid != qid or not flags & 0x8000:
        raise DnsError("the answer does not match the question")
    if flags & 0x0200:
        raise DnsError("the answer was truncated")
    offset = 12
    for _ in range(questions):
        _, offset = read_name(response, offset)
        offset += 4
    records: list[Record] = []
    wanted = TYPES[rtype] if rtype in TYPES else -1
    for _ in range(answers):
        _, offset = read_name(response, offset)
        if offset + 10 > len(response):
            raise DnsError("a record header is cut short")
        rtype_number, _, _, length = struct.unpack(">HHIH", response[offset : offset + 10])
        offset += 10
        value = _rdata(response, rtype_number, offset, length)
        offset += length
        if rtype_number == wanted and value is not None:
            records.append(Record(rtype, value))
    return flags & 0xF, records


def servers_from(text: str) -> list[str]:
    """The configured servers, or the ones in /etc/resolv.conf when the text is empty."""
    if text.strip():
        return [part.strip() for part in text.split(",") if part.strip()]
    try:
        with open("/etc/resolv.conf", encoding="ascii", errors="replace") as handle:
            lines = handle.read().splitlines()
    except OSError:
        return []
    return [
        line.split()[1] for line in lines if line.startswith("nameserver") and len(line.split()) > 1
    ]


class Resolver:
    """Asks each server in turn. One server gives one attempt, then the next one is tried."""

    def __init__(self, servers: list[str], timeout: float = 5.0) -> None:
        self.servers = servers
        self.timeout = timeout

    def query(self, name: str, rtype: str) -> list[Record]:
        """Blocking. Run it in a thread from async code."""
        if not self.servers:
            raise DnsError("no DNS server is set")
        last: Exception = DnsError("no answer")
        for server in self.servers:
            qid = secrets.randbits(16)
            family = socket.AF_INET6 if ":" in server else socket.AF_INET
            try:
                with socket.socket(family, socket.SOCK_DGRAM) as sock:
                    sock.settimeout(self.timeout)
                    sock.sendto(encode_query(name, rtype, qid), (server, PORT))
                    response, _ = sock.recvfrom(MAX_ANSWER)
                rcode, records = parse(response, qid, rtype)
            except (OSError, DnsError, struct.error) as error:
                last = DnsError(str(error))
                continue
            if rcode in (0, 3):
                return records
            last = DnsError(f"the server answered with code {rcode}")
        raise last

    async def _lookup(self, name: str, rtype: str) -> list[Record]:
        return await asyncio.to_thread(self.query, name, rtype)

    async def txt(self, name: str) -> list[str]:
        return [str(record.data) for record in await self._lookup(name, "TXT")]

    async def mx(self, name: str) -> list[tuple[int, str]]:
        return [record.data for record in await self._lookup(name, "MX")]  # type: ignore[misc]

    async def addresses(self, name: str) -> list[ipaddress.IPv4Address | ipaddress.IPv6Address]:
        found = await self._lookup(name, "A") + await self._lookup(name, "AAAA")
        return [record.data for record in found]  # type: ignore[misc]

    async def ptr(self, ip: str) -> list[str]:
        reverse = ipaddress.ip_address(ip).reverse_pointer
        return [str(record.data) for record in await self._lookup(reverse, "PTR")]
