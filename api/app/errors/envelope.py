"""Reads what an SDK sends to the envelope and store addresses of Sentry's protocol.

The grammar is in Sentry's docs: a header line, then for each item a header line and a payload.
A payload with a `length` is read by its length; without one it runs to the next newline.
Nothing here trusts the size or the type of a payload until it is checked.
"""

import json
import zlib
from dataclasses import dataclass
from typing import Any

EVENT_TYPES = frozenset({"event", "error", "default"})
MAX_ITEMS = 100


class Malformed(Exception):
    """The body is not a valid envelope or event. The text is safe to send back."""


class TooLarge(Exception):
    pass


class Unsupported(Exception):
    pass


@dataclass(frozen=True)
class Item:
    type: str
    payload: bytes


def decode(body: bytes, encoding: str, limit: int) -> bytes:
    """Unpacks a gzip or deflate body, never past `limit` bytes. Other encodings are refused."""
    name = encoding.strip().lower()
    if name in ("", "identity"):
        if len(body) > limit:
            raise TooLarge("The body is too large.")
        return body
    if name == "gzip":
        unpacker = zlib.decompressobj(16 + zlib.MAX_WBITS)
    elif name == "deflate":
        unpacker = zlib.decompressobj()
    else:
        raise Unsupported("Send the body without this Content-Encoding, or use gzip.")
    try:
        # max_length stops the unpacking at the limit, so a small body cannot grow without end.
        out = unpacker.decompress(body, limit + 1)
        if unpacker.unconsumed_tail:
            raise TooLarge("The body is too large once unpacked.")
        out += unpacker.flush()
    except zlib.error as error:
        raise Malformed("The body could not be unpacked.") from error
    if len(out) > limit:
        raise TooLarge("The body is too large once unpacked.")
    return out


def _line(raw: bytes, start: int) -> tuple[bytes, int]:
    """The line from `start` and the position after its newline, or the end of the body."""
    end = raw.find(b"\n", start)
    if end == -1:
        return raw[start:], len(raw)
    return raw[start:end], end + 1


def _object(line: bytes) -> dict[str, Any]:
    try:
        value = json.loads(line)
    except (ValueError, UnicodeDecodeError) as error:
        raise Malformed("A line of the envelope is not JSON.") from error
    if not isinstance(value, dict):
        raise Malformed("A header of the envelope is not an object.")
    return value


def items(raw: bytes) -> tuple[dict[str, Any], list[Item]]:
    """The envelope header and its items, in order. Unknown item types are kept as they are."""
    header, pos = _line(raw, 0)
    envelope = _object(header)
    found: list[Item] = []
    while pos < len(raw):
        if len(found) >= MAX_ITEMS:
            raise Malformed("The envelope has too many items.")
        head_line, pos = _line(raw, pos)
        head = _object(head_line)
        kind = head.get("type")
        if not isinstance(kind, str) or not kind:
            raise Malformed("An item has no type.")
        payload, pos = _payload(raw, pos, head.get("length"))
        found.append(Item(kind, payload))
    return envelope, found


def _payload(raw: bytes, pos: int, length: object) -> tuple[bytes, int]:
    if length is None:
        line, after = _line(raw, pos)
        return line, after
    if not isinstance(length, int) or isinstance(length, bool) or length < 0:
        raise Malformed("An item has a bad length.")
    end = pos + length
    if end > len(raw):
        raise Malformed("An item is shorter than its length.")
    # After a length-read payload only a newline or the end may follow.
    if end < len(raw) and raw[end : end + 1] != b"\n":
        raise Malformed("An item is followed by something other than a newline.")
    return raw[pos:end], min(end + 1, len(raw))


def event_json(payload: bytes) -> dict[str, Any]:
    """An event from a payload, which must be one JSON object."""
    try:
        value = json.loads(payload)
    except (ValueError, UnicodeDecodeError) as error:
        raise Malformed("The event is not JSON.") from error
    if not isinstance(value, dict):
        raise Malformed("The event is not an object.")
    return value


def store_event(raw: bytes) -> dict[str, Any]:
    """The store address takes one event as its whole body."""
    return event_json(raw)
