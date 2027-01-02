"""Reads and canonicalises the header fields of a raw message.

Messages are bytes with CRLF line ends, as the SMTP DATA command leaves them. DKIM and ARC sign
exact bytes, so this module never re-encodes a header it does not have to change. Only
`relaxed` and `simple` canonicalisation from RFC 6376 section 3.4 are here.
"""

import email.utils
from dataclasses import dataclass
from datetime import datetime


@dataclass(frozen=True)
class Field:
    """One header field. `name` is lower case. `raw` is the whole field, folds and CRLF included."""

    name: str
    raw: bytes


def split(raw: bytes) -> tuple[bytes, bytes]:
    """Return the header block and the body. The header block keeps its last CRLF."""
    if raw.startswith(b"\r\n"):
        return b"", raw[2:]
    end = raw.find(b"\r\n\r\n")
    if end == -1:
        return raw if raw.endswith(b"\r\n") else raw + b"\r\n", b""
    return raw[: end + 2], raw[end + 4 :]


def fields(raw: bytes) -> list[Field]:
    """Every header field in order. A line that starts with a space or tab continues the last
    one."""
    head, _ = split(raw)
    found: list[Field] = []
    for line in head.splitlines(keepends=True):
        if line[:1] in (b" ", b"\t") and found:
            last = found.pop()
            found.append(Field(last.name, last.raw + line))
        else:
            name, _, _ = line.partition(b":")
            found.append(Field(name.strip().decode("ascii", "replace").lower(), line))
    return found


def values(raw: bytes, name: str) -> list[str]:
    """The decoded values of every field with this name, unfolded, in message order."""
    wanted = name.lower()
    result: list[str] = []
    for field in fields(raw):
        if field.name == wanted:
            _, _, value = field.raw.partition(b":")
            unfolded = value.replace(b"\r\n", b"")
            result.append(unfolded.decode("utf-8", "replace").strip())
    return result


def from_addresses(raw: bytes) -> list[str]:
    """The addresses in every From header. DMARC needs exactly one From header."""
    out: list[str] = []
    for value in values(raw, "From"):
        out.extend(address for _, address in email.utils.getaddresses([value]) if address)
    return out


def from_domain(raw: bytes) -> str | None:
    """The domain of the single From address, in lower case, or None."""
    addresses = from_addresses(raw)
    if len(values(raw, "From")) != 1 or len(addresses) != 1 or "@" not in addresses[0]:
        return None
    return addresses[0].rsplit("@", 1)[1].lower()


def relaxed_field(field: Field) -> bytes:
    """A field in relaxed form: lower case name, one space for runs of blanks, no CRLF."""
    name, _, value = field.raw.partition(b":")
    value = value.replace(b"\r\n", b"")
    value = b" ".join(value.split())
    return name.strip().lower() + b":" + value + b"\r\n"


def simple_field(field: Field) -> bytes:
    """A field exactly as it was, CRLF included."""
    return field.raw if field.raw.endswith(b"\r\n") else field.raw + b"\r\n"


def relaxed_body(body: bytes) -> bytes:
    """The body in relaxed form: blanks at line ends go, runs of blanks shrink, empty lines at
    the end go, and a non-empty body ends with one CRLF."""
    lines = []
    for line in body.split(b"\r\n"):
        lines.append(b" ".join(line.split()))
    while lines and lines[-1] == b"":
        lines.pop()
    if not lines:
        return b""
    return b"\r\n".join(lines) + b"\r\n"


def simple_body(body: bytes) -> bytes:
    """The body in simple form: trailing empty lines become one CRLF, and an empty body is one
    CRLF."""
    stripped = body.rstrip(b"\r\n")
    if not stripped:
        return b"\r\n"
    return stripped + b"\r\n"


def prepend(raw: bytes, field_line: bytes) -> bytes:
    """Put one header field at the top. The field must already end with CRLF."""
    if not field_line.endswith(b"\r\n"):
        raise ValueError("a header line must end with CRLF")
    return field_line + raw


def word(value: str) -> str:
    """A text for a header field: printable ASCII with no space, semicolon or line break in it."""
    return "".join(ch if 0x21 <= ord(ch) <= 0x7E and ch != ";" else "_" for ch in value) or "none"


def received_line(hostname: str, helo: str, ip: str, now: datetime) -> bytes:
    """The Received field of this server for one hop. Everything from the client is cleaned
    first."""
    text = (
        f"Received: from {word(helo)} ([{word(ip)}]) by {word(hostname)} with ESMTP; "
        f"{email.utils.format_datetime(now)}\r\n"
    )
    return text.encode("ascii")


def received_count(raw: bytes) -> int:
    """How many Received headers the message has. Too many means a mail loop."""
    return sum(1 for field in fields(raw) if field.name == "received")
