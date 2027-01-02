"""Our own small DNS server, shared by the clouds. It answers for the zones of this machine, and
only on 127.0.0.1, over UDP and TCP. It is authoritative: it answers for a zone it has, refuses
every other name, and never asks another server.

The zones come from `zones(session)`, which reads the Google zones and the zones the other clouds
add to SOURCES. The app's loop calls `Server.refresh` with the result every few seconds, so a
change in the database is answered without a restart. The answer for one query is `answer`, a
plain function of the bytes and the zones, which the tests call directly.

Supported: A, AAAA, CNAME, MX, NS, PTR, SRV, TXT, SPF and CAA, and SOA and NS at the apex; one
question per query; wildcards with one label; NXDOMAIN and NODATA with the SOA, and the negative
TTL of RFC 2308 (the lower of the SOA's TTL and its MINIMUM field); a name with records below it
(an empty non-terminal) is NODATA, not NXDOMAIN. EDNS0 as RFC 6891: an OPT record in the answer
when the query has one, BADVERS for any version but 0, and FORMERR for a malformed OPT. A query
for ANY gets one HINFO "RFC8482" record, as RFC 8482 allows, so that ANY cannot amplify. UDP
answers never go above 512 bytes, whatever size the query advertises.
Not supported: DNS updates, zone transfers, recursion, DNSSEC and EDNS options. Anything else is
refused with the DNS rcode that says so (NOTIMP, FORMERR or REFUSED). A refusal is not
authoritative, so its AA bit is clear."""

import asyncio
import ipaddress
import struct
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.cloud.network import acme
from app.cloud.network import google_dns_data as rdata
from app.cloud.network.tables_google import NetworkGoogleRecord, NetworkGoogleResource

UDP_LIMIT = 512
TCP_LIMIT = 65535
TCP_IDLE_SECONDS = 10.0
NOERROR, FORMERR, NXDOMAIN, NOTIMP, REFUSED, BADVERS = 0, 1, 3, 4, 5, 16
POINTER = b"\xc0\x0c"  # the question name, at offset 12
# The dns-01 answers of ACME orders in progress are served for their names, in zones we hold only.
ACME_LABEL = "_acme-challenge."
ACME_TTL = 60
TYPE_ANY = 255
TYPE_SOA = 6
TYPE_HINFO = 13
TYPE_OPT = 41
CLASS_IN = 1
NEGATIVE_TTL = 300
HINFO_TTL = 3600
HINFO_DATA = b"\x07RFC8482\x00"  # CPU "RFC8482", an empty OS string
MAX_NAME = 255
Key = tuple[str, int]


@dataclass
class Zone:
    """A zone the server answers for. `name` is lower case with its dot; `rrsets` maps a name
    and a type code to its TTL and data; the apex NS and SOA are in it too."""

    name: str
    serial: int
    nameservers: list[str]
    rrsets: dict[Key, tuple[int, list[str]]] = field(default_factory=dict)


@dataclass(frozen=True)
class Edns:
    """The OPT record of a query: its version, and whether its options are well formed."""

    version: int
    malformed: bool = False


# Each source returns the zones it knows. The Google part is first; another cloud adds its own.
async def _google_zones(session: AsyncSession) -> list[Zone]:
    zones: dict[tuple[str, str], Zone] = {}
    rows = await session.execute(
        select(NetworkGoogleResource).where(
            NetworkGoogleResource.service == "dns",
            NetworkGoogleResource.collection == "managedZones",
        )
    )  # fmt: skip
    for row in rows.scalars():
        name = str(row.body.get("dnsName", "")).lower()
        if not name.endswith("."):
            continue
        servers = [str(item) for item in row.body.get("nameServers", [])]
        zone = Zone(name=name, serial=row.version, nameservers=servers)
        if servers:
            zone.rrsets[(name, 2)] = (21600, servers)
            soa = f"{servers[0]} hostmaster.{name} {row.version} 21600 3600 259200 300"
            zone.rrsets[(name, TYPE_SOA)] = (21600, [soa])
        zones[(row.project, row.name)] = zone
    records = await session.execute(select(NetworkGoogleRecord))
    for record in records.scalars():
        zone = zones.get((record.project, record.zone))
        if zone is None:
            continue
        code = rdata.CODES.get(record.type)
        if code is not None:
            zone.rrsets[(record.name, code)] = (record.ttl, list(record.rrdatas))
    return list(zones.values())


SOURCES: list[Callable[[AsyncSession], Awaitable[list[Zone]]]] = [_google_zones]


async def zones(session: AsyncSession) -> list[Zone]:
    """Every zone of this machine, from every source. Two zones with one name are one zone, and
    the first source keeps its records."""
    found: dict[str, Zone] = {}
    for source in SOURCES:
        for zone in await source(session):
            found.setdefault(zone.name, zone)
    return list(found.values())


# The wire form of a name, read with pointers, and of a question.
def _name(packet: bytes, offset: int) -> tuple[str, int]:
    labels: list[str] = []
    end = -1
    jumps = 0
    while True:
        if offset >= len(packet):
            raise ValueError("name runs past the packet")
        length = packet[offset]
        if length & 0xC0 == 0xC0:
            if offset + 1 >= len(packet):
                raise ValueError("pointer runs past the packet")
            if end < 0:
                end = offset + 2
            offset = ((length & 0x3F) << 8) | packet[offset + 1]
            jumps += 1
            if jumps > 32:
                raise ValueError("too many pointers")
            continue
        if length & 0xC0:
            raise ValueError("unknown label type")
        if length == 0:
            break
        raw = packet[offset + 1 : offset + 1 + length]
        if len(raw) != length:
            raise ValueError("label runs past the packet")
        labels.append(raw.decode("ascii", "replace").lower())
        offset += 1 + length
    name = ".".join(labels) + "." if labels else "."
    # RFC 1035 2.3.4: at most 255 octets on the wire; the dotted form adds one octet for the root.
    if len(name) + 1 > MAX_NAME:
        raise ValueError("name is longer than 255 octets")
    return name, (end if end >= 0 else offset + 1)


def _question(packet: bytes) -> tuple[str, int, int, int]:
    name, offset = _name(packet, 12)
    if offset + 4 > len(packet):
        raise ValueError("question runs past the packet")
    qtype, qclass = struct.unpack_from("!HH", packet, offset)
    return name, qtype, qclass, offset + 4


def _edns(packet: bytes, offset: int) -> Edns | None:
    """The OPT record of the additional section, or None. Raises ValueError when the packet
    itself is broken, and marks an OPT whose options do not parse as malformed (RFC 6891 6.1.2).
    A second OPT, or an OPT with a name other than the root, is broken as well."""
    ancount, nscount = struct.unpack_from("!HH", packet, 6)
    arcount = struct.unpack_from("!H", packet, 10)[0]
    skip = ancount + nscount
    found: Edns | None = None
    for index in range(skip + arcount):
        name, pos = _name(packet, offset)
        if pos + 10 > len(packet):
            raise ValueError("record runs past the packet")
        rtype, _rclass, ttl, rdlen = struct.unpack_from("!HHIH", packet, pos)
        data = pos + 10
        if data + rdlen > len(packet):
            raise ValueError("record data runs past the packet")
        offset = data + rdlen
        if index < skip or rtype != TYPE_OPT:
            continue
        if name != "." or found is not None:
            raise ValueError("a query may have one OPT record, at the root")
        found = Edns(version=(ttl >> 16) & 0xFF, malformed=not _options_ok(packet, data, rdlen))
    return found


def _options_ok(packet: bytes, start: int, size: int) -> bool:
    """Each EDNS option is a code, a length and that many bytes, and they fill the data exactly."""
    pos, end = start, start + size
    while pos < end:
        if pos + 4 > end:
            return False
        _code, length = struct.unpack_from("!HH", packet, pos)
        pos += 4 + length
    return pos == end


def _header(query_id: int, flags: int, counts: tuple[int, int, int, int]) -> bytes:
    return struct.pack("!HHHHHH", query_id, flags, *counts)


def _flags(opcode: int, rd: bool, rcode: int, truncated: bool, aa: bool) -> int:
    flags = 0x8000 | (opcode << 11) | (rcode & 0x0F)  # QR
    if aa:
        flags |= 0x0400
    if rd:
        flags |= 0x0100
    if truncated:
        flags |= 0x0200
    return flags


def _rr(owner: bytes, rtype: int, ttl: int, data: bytes) -> bytes:
    return owner + struct.pack("!HHIH", rtype, CLASS_IN, ttl, len(data)) + data


def _opt_rr(rcode: int) -> bytes:
    """The OPT record of an answer: version 0, no flags, and the top eight bits of the RCODE
    (RFC 6891 6.1.3). The size it advertises is the one we keep to."""
    extended = (rcode >> 4) & 0xFF
    return b"\x00" + struct.pack("!HHIH", TYPE_OPT, UDP_LIMIT, extended << 24, 0)


def _rdata(rtype: int, values: list[str]) -> list[bytes]:
    names = {code: name for name, code in rdata.CODES.items()}
    text = names.get(rtype)
    if text is None:
        return []
    return [rdata.wire(text, value) for value in values]


def _collect(zone: Zone, name: str, qtype: int) -> list[tuple[int, int, bytes]]:
    """Every record of `name` that answers the type: a CNAME always does, as the name is one."""
    out: list[tuple[int, int, bytes]] = []
    for (owner, code), (ttl, values) in zone.rrsets.items():
        if owner != name:
            continue
        if qtype == TYPE_ANY or code in (qtype, rdata.CODES["CNAME"]):
            out.extend((code, ttl, data) for data in _rdata(code, values))
    return out


def _find(zone: Zone, qname: str, qtype: int) -> tuple[list[tuple[int, int, bytes]], bool]:
    """The records answering the question, and whether the name exists in the zone. A name with
    no records of its own takes the wildcard of its parent, with one label in place of the first.
    A name with records below it exists too (an empty non-terminal, RFC 2308 2.2: NODATA)."""
    exists = any(owner == qname or owner.endswith("." + qname) for owner, _ in zone.rrsets)
    if exists or qname == zone.name or "." not in qname[:-1]:
        return _collect(zone, qname, qtype), exists
    parent = qname.split(".", 1)[1]
    wildcard = "*." + parent
    if parent == "." or not any(owner == wildcard for owner, _ in zone.rrsets):
        return [], False
    found = _collect(zone, wildcard, qtype)
    return [(code, ttl, data) for code, ttl, data in found], True


def _any_answer(
    zone: Zone, qname: str, records: list[tuple[int, int, bytes]]
) -> list[tuple[int, int, bytes]]:
    """RFC 8482: a query for ANY gets one HINFO record, unless the name is a CNAME, which is
    answered as it is. Without this, ANY would return every record of a name, and a small query
    would get a large answer."""
    if not records or (qname, rdata.CODES["CNAME"]) in zone.rrsets:
        return records
    return [(TYPE_HINFO, HINFO_TTL, HINFO_DATA)]


def _zone_for(zones_: list[Zone], qname: str) -> Zone | None:
    best: Zone | None = None
    for zone in zones_:
        if (qname == zone.name or qname.endswith("." + zone.name)) and (
            best is None or len(zone.name) > len(best.name)
        ):
            best = zone
    return best


def _negative_soa(zone: Zone) -> list[bytes]:
    """The SOA for a negative answer, with the negative TTL of RFC 2308 5: the lower of the SOA's
    own TTL and its MINIMUM field, which is the seventh field of the SOA data."""
    soa = zone.rrsets.get((zone.name, TYPE_SOA))
    if soa is None:
        return []
    ttl, values = soa
    minimum = int(values[0].split()[6])
    negative = min(ttl, minimum) if minimum >= 0 else NEGATIVE_TTL
    return [_rr(rdata.name_wire(zone.name), TYPE_SOA, negative, rdata.wire("SOA", values[0]))]


def _reply(
    query_id: int,
    rd: bool,
    opcode: int,
    rcode: int,
    question: bytes,
    answers: list[bytes],
    authority: list[bytes],
    edns: Edns | None,
    *,
    aa: bool,
    over_udp: bool,
) -> bytes:
    """The packet. An OPT record goes in when the query had one (RFC 6891 7). An answer that does
    not fit is cut to the header, the question and the OPT record, with the TC bit set."""
    opt = _opt_rr(rcode) if edns is not None else b""
    counts = (1 if question else 0, len(answers), len(authority), 1 if opt else 0)
    size = 12 + len(question) + sum(len(item) for item in answers + authority) + len(opt)
    limit = UDP_LIMIT if over_udp else TCP_LIMIT
    if size > limit:
        head = _header(query_id, _flags(opcode, rd, rcode, True, aa), (counts[0], 0, 0, counts[3]))
        return head + question + opt
    head = _header(query_id, _flags(opcode, rd, rcode, False, aa), counts)
    return head + question + b"".join(answers) + b"".join(authority) + opt


def answer(query: bytes, zones_: list[Zone], *, over_udp: bool = True) -> bytes:
    """The response to one query packet, or b"" for a packet that is a response itself. A packet
    that cannot be read gets FORMERR, with its id when it has one."""
    if len(query) < 12:
        return b""
    query_id, flags = struct.unpack_from("!HH", query, 0)
    if flags & 0x8000:
        return b""
    opcode = (flags >> 11) & 0x0F
    rd = bool(flags & 0x0100)
    try:
        qname, qtype, qclass, end = _question(query)
        qdcount = struct.unpack_from("!H", query, 4)[0]
        edns = _edns(query, end)
    except (ValueError, struct.error):
        return _reply(query_id, rd, opcode, FORMERR, b"", [], [], None, aa=False, over_udp=over_udp)
    question = query[12:end]

    def refuse(rcode: int) -> bytes:
        return _reply(
            query_id, rd, opcode, rcode, question, [], [], edns, aa=False, over_udp=over_udp
        )

    if qdcount != 1:
        return refuse(FORMERR)
    if opcode != 0:
        return refuse(NOTIMP)
    if edns is not None and edns.malformed:
        return refuse(FORMERR)
    if edns is not None and edns.version != 0:
        return refuse(BADVERS)
    zone = _zone_for(zones_, qname)
    if zone is None or qclass not in (CLASS_IN, 255):
        return refuse(REFUSED)
    if qtype == rdata.CODES["TXT"] and qname.startswith(ACME_LABEL) and qclass == CLASS_IN:
        # The answers are keyed without the root dot that `_name` adds to the query name.
        values = acme.ANSWERS.dns_values(qname.removesuffix("."))
        if values:
            txt = [
                _rr(POINTER, rdata.CODES["TXT"], ACME_TTL, rdata.wire("TXT", f'"{v}"'))
                for v in values
            ]
            return _reply(
                query_id, rd, opcode, NOERROR, question, txt, [], edns, aa=True, over_udp=over_udp
            )
    records, exists = _find(zone, qname, qtype)
    if qtype == TYPE_ANY:
        records = _any_answer(zone, qname, records)
    answers = [_rr(POINTER, code, ttl, data) for code, ttl, data in records]
    authority = _negative_soa(zone) if not answers else []
    rcode = NOERROR if exists else NXDOMAIN
    return _reply(
        query_id, rd, opcode, rcode, question, answers, authority, edns, aa=True, over_udp=over_udp
    )


class Server:
    """The listeners on 127.0.0.1. `refresh` sets the zones; `start` and `stop` open and close
    the sockets. Another address is refused, as the server has no access control."""

    def __init__(self, host: str, port: int) -> None:
        if not ipaddress.ip_address(host).is_loopback:
            raise ValueError("The DNS server listens on 127.0.0.1 only.")
        self.host = host
        self.port = port
        self.zones: list[Zone] = []
        self._udp: asyncio.DatagramTransport | None = None
        self._tcp: asyncio.Server | None = None

    def refresh(self, zones_: list[Zone]) -> None:
        self.zones = list(zones_)

    async def start(self) -> None:
        loop = asyncio.get_running_loop()
        transport, _ = await loop.create_datagram_endpoint(
            lambda: _Udp(self), local_addr=(self.host, self.port)
        )
        self._udp = transport
        self._tcp = await asyncio.start_server(self._stream, self.host, self.port, limit=TCP_LIMIT)

    async def stop(self) -> None:
        if self._udp is not None:
            self._udp.close()
            self._udp = None
        if self._tcp is not None:
            self._tcp.close()
            await self._tcp.wait_closed()
            self._tcp = None

    async def _stream(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        try:
            while True:
                head = await asyncio.wait_for(reader.readexactly(2), TCP_IDLE_SECONDS)
                size = struct.unpack("!H", head)[0]
                query = await asyncio.wait_for(reader.readexactly(size), TCP_IDLE_SECONDS)
                reply = answer(query, self.zones, over_udp=False)
                if reply:
                    writer.write(struct.pack("!H", len(reply)) + reply)
                    await writer.drain()
        except (asyncio.IncompleteReadError, TimeoutError, ConnectionError):
            pass
        finally:
            writer.close()


class _Udp(asyncio.DatagramProtocol):
    def __init__(self, server: Server) -> None:
        self.server = server
        self.transport: Any = None

    def connection_made(self, transport: Any) -> None:
        self.transport = transport

    def datagram_received(self, data: bytes, addr: Any) -> None:
        reply = answer(data, self.server.zones, over_udp=True)
        if reply:
            self.transport.sendto(reply, addr)
