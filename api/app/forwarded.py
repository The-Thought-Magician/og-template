"""Turns a received message into the one that is forwarded.

Header lines are kept as their original bytes and the body is never parsed, so signed parts,
attachments and odd charsets arrive as they were, and broken mail cannot make this fail.
"""

import re
from collections.abc import Iterable
from email.header import Header, decode_header, make_header
from email.utils import formataddr, getaddresses

# An SMTP line may hold 998 bytes before its line end.
LINE = 998
FIELD = re.compile(rb"([!-9;-~]{1,200})[ \t]*:")
ADDRESS = re.compile(r'[^@\s<>()\[\],;:"\\]+@[^@\s<>()\[\],;:"\\]+')
# Their signature no longer matches, or they could mislead the next server or the reader.
DROPPED = {
    "authentication-results",
    "bcc",
    "dkim-signature",
    "from",
    "received",
    "return-path",
    "sender",
}

Fields = list[tuple[str, list[bytes]]]


def _split(raw: bytes) -> tuple[Fields, list[bytes]]:
    """The header fields and the body lines. A line that is no header starts the body."""
    lines = re.split(rb"\r\n|\r|\n", raw)
    fields: Fields = []
    for index, line in enumerate(lines):
        if not line:
            return fields, lines[index + 1 :]
        match = FIELD.match(line)
        if line[:1] in (b" ", b"\t") and fields:
            fields[-1][1].append(line)
        elif match:
            fields.append((match[1].decode().lower(), [line]))
        elif index or not line.startswith(b"From "):
            return fields, lines[index:]
    return fields, []


def _values(fields: Fields, name: str) -> list[str]:
    return [
        b"".join(lines).partition(b":")[2].decode(errors="replace").strip()
        for found, lines in fields
        if found == name
    ]


def _clean(text: str) -> str:
    """One line without control characters or broken code points."""
    return "".join(c for c in " ".join(text.split()) if c.isprintable())


def _decoded(value: str) -> str:
    try:
        value = str(make_header(decode_header(value)))
    except Exception:  # The stdlib raises many kinds for a broken word or an unknown charset.
        pass
    return _clean(value)


def summary(raw: bytes) -> tuple[str, str]:
    """Sender and subject as readable text, for storing."""
    fields, _ = _split(raw)
    sender, subject = (_decoded(next(iter(_values(fields, n)), "")) for n in ("from", "subject"))
    return sender, subject


def addressed_to(recipients: Iterable[str], ours: frozenset[str]) -> str | None:
    for _, address in getaddresses(list(recipients), strict=False):
        if address.lower() in ours:
            return address.lower()
    return None


def _address(name: str, address: str) -> str:
    if name.isascii():
        return formataddr((name, address))
    return f"{Header(name, 'utf-8').encode(linesep=chr(13) + chr(10))} <{address}>"


def _fold(line: bytes) -> list[bytes]:
    lines = []
    while len(line) > LINE:
        space = line.rfind(b" ", 1, LINE)
        cut = space if space > 0 else LINE
        lines.append(line[:cut])
        line = line[cut:] if space > 0 else b" " + line[cut:]
    return [*lines, line]


def rewrite(raw: bytes, our: str, ours: frozenset[str]) -> bytes | None:
    """The message to forward as `our` address, or None when forwarding it could loop."""
    fields, body = _split(raw)
    senders = _values(fields, "from")
    if (
        any(value.lower() in ours for value in _values(fields, "x-forwarded-by"))
        or "<>" in _values(fields, "return-path")
        or addressed_to(senders, ours)
    ):
        return None
    sender = next(iter(senders), "")
    found = getaddresses([sender])
    valid = [(_decoded(name), a) for name, a in found if a.isascii() and ADDRESS.fullmatch(a)]
    name, address = found[0]
    label = _decoded(name) or _clean(address) or _decoded(sender) or "Unknown sender"
    added = [f"From: {_address(f'{label[:200]} via {our}', our)}"]
    if valid and not _values(fields, "reply-to"):
        added.append("Reply-To: " + ", ".join(_address(n[:200], a) for n, a in valid))
    added.append(f"X-Forwarded-By: {our}")
    kept = [
        line
        for field, lines in fields
        if field not in DROPPED and not field.startswith(("arc-", "resent-", "resend-"))
        for line in lines
    ]
    # An encoded name is already folded, so each of its lines is measured by itself.
    new = [line for header in added for line in header.encode().split(b"\r\n")]
    header = [part for line in [*new, *kept] for part in _fold(line)]
    return b"\r\n".join(header) + b"\r\n\r\n" + b"\r\n".join(body)
