"""The data of a Cloud DNS record set: it is checked when it is written, and it is turned into the
wire form the DNS server answers with. Only the types listed in SUPPORTED are accepted; the others
are refused, because the server could not answer them."""

import ipaddress
import re
import struct

from app.cloud.network.google_values import invalid, not_built

SUPPORTED = ("A", "AAAA", "CNAME", "MX", "NS", "PTR", "SRV", "TXT", "SPF", "CAA")
CODES = {
    "A": 1, "NS": 2, "CNAME": 5, "SOA": 6, "PTR": 12, "MX": 15, "TXT": 16,
    "AAAA": 28, "SRV": 33, "SPF": 99, "CAA": 257,
}  # fmt: skip
LABEL = re.compile(r"^(\*|[A-Za-z0-9_]([A-Za-z0-9_-]{0,61}[A-Za-z0-9_])?)$")
MAX_NAME = 253
MAX_STRING = 255


def fqdn(name: str) -> str:
    """The name in lower case with its trailing dot, or a refusal when a label is not valid."""
    text = name.strip().lower()
    if text in ("", "."):
        raise invalid("A record name cannot be empty.")
    if not text.endswith("."):
        raise invalid("A record name must end with a dot, as Cloud DNS writes it.")
    body = text[:-1]
    if len(text) > MAX_NAME or any(not LABEL.match(part) for part in body.split(".")):
        raise invalid(f"The record name {name} is not a valid DNS name.")
    return text


def _dotted(value: str, what: str) -> str:
    if not value.endswith("."):
        raise invalid(f"The {what} must end with a dot, as Cloud DNS writes it.")
    return fqdn(value)


def _quoted(text: str) -> list[str]:
    """The strings of a TXT or SPF data: each one in double quotes, at most 255 bytes."""
    parts: list[str] = []
    index = 0
    while index < len(text):
        if text[index] in " \t":
            index += 1
            continue
        if text[index] != '"':
            raise invalid("TXT data must be quoted strings, as Cloud DNS writes them.")
        chars: list[str] = []
        index += 1
        while True:
            if index >= len(text):
                raise invalid("A TXT string is not closed.")
            char = text[index]
            if char == '"':
                index += 1
                break
            if char == "\\" and index + 1 < len(text):
                chars.append(text[index + 1])
                index += 2
                continue
            chars.append(char)
            index += 1
        value = "".join(chars)
        if len(value.encode()) > MAX_STRING:
            raise invalid("A TXT string is longer than 255 bytes.")
        parts.append(value)
    if not parts:
        raise invalid("TXT data cannot be empty.")
    return parts


def _quote(value: str) -> str:
    return '"' + value.replace("\\", "\\\\").replace('"', '\\"') + '"'


def check(rtype: str, rrdatas: list[str]) -> list[str]:
    """The data in the form Cloud DNS returns it, or a refusal."""
    if rtype == "SOA":
        raise invalid("SOA records are written by the zone itself, not by a client.")
    if rtype not in SUPPORTED:
        raise not_built(f"The record type {rtype} is not served by our DNS server.")
    if not rrdatas:
        raise invalid("A record set needs at least one rrdata.")
    return [_check_one(rtype, value.strip()) for value in rrdatas]


def _check_one(rtype: str, value: str) -> str:
    if rtype == "A":
        return str(_address(value, 4))
    if rtype == "AAAA":
        return str(_address(value, 6))
    if rtype in ("CNAME", "NS", "PTR"):
        return _dotted(value, "name")
    if rtype == "MX":
        parts = value.split()
        if len(parts) != 2 or not parts[0].isdigit() or int(parts[0]) > 65535:
            raise invalid(
                "MX data is a preference and a host name, such as `10 mail.example.com.`."
            )
        return f"{int(parts[0])} {_dotted(parts[1], 'mail host')}"
    if rtype == "SRV":
        parts = value.split()
        if len(parts) != 4 or not all(part.isdigit() and int(part) < 65536 for part in parts[:3]):
            raise invalid("SRV data is priority, weight, port and target.")
        return f"{int(parts[0])} {int(parts[1])} {int(parts[2])} {_dotted(parts[3], 'target')}"
    if rtype == "CAA":
        parts = value.split(None, 2)
        if len(parts) != 3 or not parts[0].isdigit() or int(parts[0]) > 255:
            raise invalid('CAA data is flags, a tag and a value, such as `0 issue "ca.example"`.')
        if parts[1] not in ("issue", "issuewild", "iodef"):
            raise not_built("Only the issue, issuewild and iodef CAA tags are served.")
        return f"{int(parts[0])} {parts[1]} {_quote(parts[2].strip().strip(chr(34)))}"
    values = _quoted(value)
    return " ".join(_quote(part) for part in values)


def _address(value: str, version: int) -> ipaddress.IPv4Address | ipaddress.IPv6Address:
    try:
        address = ipaddress.ip_address(value)
    except ValueError:
        raise invalid(f"{value} is not an IP address.") from None
    if address.version != version:
        raise invalid(f"{value} is not an IPv{version} address.")
    return address


def wire(rtype: str, data: str) -> bytes:
    """The rdata bytes of one checked value, uncompressed."""
    if rtype == "A" or rtype == "AAAA":
        return ipaddress.ip_address(data).packed
    if rtype in ("CNAME", "NS", "PTR"):
        return name_wire(data)
    if rtype == "SOA":
        mname, rname, *numbers = data.split(" ")
        return name_wire(mname) + name_wire(rname) + struct.pack("!5I", *map(int, numbers))
    if rtype == "MX":
        pref, host = data.split(" ", 1)
        return struct.pack("!H", int(pref)) + name_wire(host)
    if rtype == "SRV":
        prio, weight, port, target = data.split(" ", 3)
        return struct.pack("!HHH", int(prio), int(weight), int(port)) + name_wire(target)
    if rtype == "CAA":
        flags, tag, value = data.split(" ", 2)
        raw_value = _quoted(value)[0].encode()
        return bytes([int(flags), len(tag)]) + tag.encode() + raw_value
    out = b""
    for part in _quoted(data):
        raw = part.encode()
        out += bytes([len(raw)]) + raw
    return out


def name_wire(name: str) -> bytes:
    """A name as labels, with no compression."""
    out = b""
    for label in name.rstrip(".").split("."):
        if label:
            raw = label.encode()
            out += bytes([len(raw)]) + raw
    return out + b"\x00"
