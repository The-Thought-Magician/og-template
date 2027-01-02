"""AMQP 1.0 data: the encoding and decoding of values, and of messages.

A plain Python value maps to an AMQP type: None, bool, str (string), bytes (binary), list,
dict (map), uuid.UUID, float (double) and int (int or long).
Wrappers keep the type the wire needs: UByte, UShort, UInt, ULong, Timestamp, Symbol, Array,
Described and Opaque. Decoding gives the same wrappers back, so a value that is read and
written again keeps its type.
"""

from __future__ import annotations

import struct
import uuid
from dataclasses import dataclass, field
from typing import Any

MAX_DEPTH = 32
MAX_ITEMS = 65536


class CodecError(ValueError):
    """The bytes are not valid AMQP 1.0 data."""


class UByte(int):
    """An AMQP ubyte."""


class UShort(int):
    """An AMQP ushort."""


class UInt(int):
    """An AMQP uint."""


class ULong(int):
    """An AMQP ulong."""


class Timestamp(int):
    """An AMQP timestamp: milliseconds since the Unix epoch."""


class Symbol(str):
    """An AMQP symbol: an ASCII name, such as a mechanism or an error condition."""


@dataclass(frozen=True)
class Described:
    """A value with a descriptor, such as a performative or a message section."""

    descriptor: Any
    value: Any


@dataclass(frozen=True)
class Array:
    """An AMQP array. Every item shares one constructor, given as its type code."""

    items: list[Any]
    code: int


@dataclass(frozen=True)
class Opaque:
    """A value kept as bytes, such as a decimal or a char: it is written back unchanged."""

    code: int
    data: bytes


@dataclass
class Message:
    """The sections of an AMQP message. Each section is optional and empty by default."""

    header: dict[str, Any] = field(default_factory=dict)
    delivery_annotations: dict[str, Any] = field(default_factory=dict)
    annotations: dict[str, Any] = field(default_factory=dict)
    properties: dict[str, Any] = field(default_factory=dict)
    application: dict[str, Any] = field(default_factory=dict)
    data: list[bytes] = field(default_factory=list)
    value: Any = None
    # An amqp-sequence body, kept apart from amqp-value so it is sent back with its own type.
    sequence: list[Any] | None = None
    footer: dict[str, Any] = field(default_factory=dict)


# Constructors with a fixed size: code -> (struct format, the type the value comes back as).
_FIXED: dict[int, tuple[str, Any]] = {
    0x50: (">B", UByte),
    0x60: (">H", UShort),
    0x70: (">I", UInt),
    0x80: (">Q", ULong),
    0x51: (">b", int),
    0x61: (">h", int),
    0x71: (">i", int),
    0x81: (">q", int),
    0x52: (">B", UInt),
    0x53: (">B", ULong),
    0x54: (">b", int),
    0x55: (">b", int),
    0x72: (">f", float),
    0x82: (">d", float),
    0x83: (">q", Timestamp),
}
# Constructors with no body: code -> value.
_CONSTANTS: dict[int, Any] = {0x40: None, 0x41: True, 0x42: False, 0x43: UInt(0), 0x44: ULong(0)}
# Decimal and char values are kept as bytes: code -> size in bytes.
_OPAQUE = {0x74: 4, 0x84: 8, 0x94: 16, 0x73: 4}
# Variable-size constructors with a one-byte and a four-byte size.
_SIZED_1 = {0xA0, 0xA1, 0xA3}
_SIZED_4 = {0xB0, 0xB1, 0xB3}
# Lists, maps and arrays: one-byte sizes, then four-byte sizes.
_COMPOUND_1 = {0xC0, 0xC1, 0xE0}
_COMPOUND_4 = {0xD0, 0xD1, 0xF0}

HEADER_FIELDS = ("durable", "priority", "ttl", "first-acquirer", "delivery-count")
PROPERTY_FIELDS = (
    "message-id",
    "user-id",
    "to",
    "subject",
    "reply-to",
    "correlation-id",
    "content-type",
    "content-encoding",
    "absolute-expiry-time",
    "creation-time",
    "group-id",
    "group-sequence",
    "reply-to-group-id",
)


# Encoding


def encode(value: Any) -> bytes:
    """Encodes one value with its constructor."""
    if value is None:
        return b"\x40"
    if isinstance(value, bool):
        return b"\x41" if value else b"\x42"
    if isinstance(value, Described):
        return b"\x00" + encode(value.descriptor) + encode(value.value)
    if isinstance(value, Array):
        return _array(value)
    if isinstance(value, Opaque):
        return bytes([value.code]) + value.data
    return _encode_number(value) or _encode_text(value)


def _encode_number(value: Any) -> bytes | None:
    """Encodes a number. A value too big for its type is refused, not a struct error."""
    try:
        return _number_bytes(value)
    except struct.error as error:
        raise CodecError("A number is out of range for its type.") from error


def _number_bytes(value: Any) -> bytes | None:
    """The wrappers are checked first, because each is an int too."""
    if isinstance(value, UByte):
        return b"\x50" + struct.pack(">B", value)
    if isinstance(value, UShort):
        return b"\x60" + struct.pack(">H", value)
    if isinstance(value, UInt):
        return _uint(value)
    if isinstance(value, ULong):
        return _ulong(value)
    if isinstance(value, Timestamp):
        return b"\x83" + struct.pack(">q", value)
    if isinstance(value, int):
        if -(2**31) <= value < 2**31:
            return b"\x71" + struct.pack(">i", value)
        return b"\x81" + struct.pack(">q", value)  # Raises for a value past 64 bits.
    if isinstance(value, float):
        return b"\x82" + struct.pack(">d", value)
    return None


def _encode_text(value: Any) -> bytes:
    """Encodes the text, the binary, the uuid and the containers."""
    if isinstance(value, Symbol):
        return _sized(_text_bytes(value, "ascii"), 0xA3, 0xB3)
    if isinstance(value, str):
        return _sized(_text_bytes(value, "utf-8"), 0xA1, 0xB1)
    if isinstance(value, (bytes, bytearray)):
        return _sized(bytes(value), 0xA0, 0xB0)
    if isinstance(value, uuid.UUID):
        return b"\x98" + value.bytes
    if isinstance(value, dict):
        body = b"".join(encode(key) + encode(item) for key, item in value.items())
        return _compound(2 * len(value), body, 0xC1, 0xD1)
    if isinstance(value, (list, tuple)):
        if not value:
            return b"\x45"
        return _compound(len(value), b"".join(encode(item) for item in value), 0xC0, 0xD0)
    raise CodecError(f"This type cannot be sent: {type(value).__name__}")


def _text_bytes(value: str, encoding: str) -> bytes:
    try:
        return value.encode(encoding)
    except UnicodeEncodeError as error:
        raise CodecError(f"This text cannot be sent as {encoding}.") from error


def _uint(value: int) -> bytes:
    if value == 0:
        return b"\x43"
    if value < 256:
        return b"\x52" + struct.pack(">B", value)
    return b"\x70" + struct.pack(">I", value)


def _ulong(value: int) -> bytes:
    if value == 0:
        return b"\x44"
    if value < 256:
        return b"\x53" + struct.pack(">B", value)
    return b"\x80" + struct.pack(">Q", value)


def _sized(data: bytes, code8: int, code32: int) -> bytes:
    if len(data) < 256:
        return bytes([code8, len(data)]) + data
    return bytes([code32]) + struct.pack(">I", len(data)) + data


def _compound(count: int, body: bytes, code8: int, code32: int) -> bytes:
    """A list, map or array: the size counts the count field and the items."""
    if count < 256 and len(body) + 1 < 256:
        return bytes([code8, len(body) + 1, count]) + body
    return bytes([code32]) + struct.pack(">II", len(body) + 4, count) + body


def _array(value: Array) -> bytes:
    """The constructor is written once, then each item without its own constructor."""
    body = b"".join(_array_item(value.code, item) for item in value.items)
    return _compound(len(value.items), bytes([value.code]) + body, 0xE0, 0xF0)


def _array_item(code: int, item: Any) -> bytes:
    if code == 0x00:
        return encode(item.descriptor) + encode(item.value)
    if code in _FIXED:
        return struct.pack(_FIXED[code][0], item)
    if code == 0x56:
        return bytes([1 if item else 0])
    if code == 0x98:
        return item.bytes
    if code in _SIZED_1 or code in _SIZED_4:
        data = bytes(item) if isinstance(item, (bytes, bytearray)) else item.encode("utf-8")
        size = bytes([len(data)]) if code in _SIZED_1 else struct.pack(">I", len(data))
        return size + data
    if code in (0x40, 0x41, 0x42, 0x43, 0x44, 0x45):
        return b""
    raise CodecError(f"An array cannot hold the type 0x{code:02x}.")


# Decoding


def decode_value(data: bytes, pos: int = 0) -> tuple[Any, int]:
    """Decodes the value at pos and returns it with the position after it."""
    return _value(data, pos, 0)


def decode_all(data: bytes) -> list[Any]:
    """Decodes values one after another until the data ends."""
    values: list[Any] = []
    pos = 0
    while pos < len(data):
        value, pos = _value(data, pos, 0)
        values.append(value)
    return values


def _value(data: bytes, pos: int, depth: int) -> tuple[Any, int]:
    if pos >= len(data):
        raise CodecError("The data ends early.")
    return _body(data[pos], data, pos + 1, depth)


def _body(code: int, data: bytes, pos: int, depth: int) -> tuple[Any, int]:
    """Decodes the body of a value whose constructor is code; pos is just after the constructor."""
    if depth > MAX_DEPTH:
        raise CodecError("The data is nested too deep.")
    if code == 0x45:
        return [], pos
    if code in _CONSTANTS:
        return _CONSTANTS[code], pos
    if code in _FIXED:
        fmt, wrap = _FIXED[code]
        size = struct.calcsize(fmt)
        return wrap(struct.unpack(fmt, _take(data, pos, size))[0]), pos + size
    if code == 0x56:
        return _take(data, pos, 1) != b"\x00", pos + 1
    if code == 0x98:
        return uuid.UUID(bytes=_take(data, pos, 16)), pos + 16
    if code in _OPAQUE:
        size = _OPAQUE[code]
        return Opaque(code, _take(data, pos, size)), pos + size
    if code == 0x00:
        descriptor, pos = _value(data, pos, depth + 1)
        value, pos = _value(data, pos, depth + 1)
        return Described(descriptor, value), pos
    if code in _SIZED_1 or code in _SIZED_4:
        width = 1 if code in _SIZED_1 else 4
        size = _unsigned(data, pos, width)
        raw = _take(data, pos + width, size)
        return _text(code, raw), pos + width + size
    if code in _COMPOUND_1 or code in _COMPOUND_4:
        return _compound_body(code, data, pos, depth)
    raise CodecError(f"Unknown type code 0x{code:02x}.")


def _take(data: bytes, pos: int, count: int) -> bytes:
    if count < 0 or pos + count > len(data):
        raise CodecError("The data ends early.")
    return data[pos : pos + count]


def _unsigned(data: bytes, pos: int, width: int) -> int:
    return int.from_bytes(_take(data, pos, width), "big")


def _text(code: int, raw: bytes) -> Any:
    try:
        if code in (0xA0, 0xB0):
            return raw
        if code in (0xA3, 0xB3):
            return Symbol(raw.decode("ascii"))
        return raw.decode("utf-8")
    except UnicodeDecodeError as error:
        raise CodecError("The text is not valid.") from error


def _compound_body(code: int, data: bytes, pos: int, depth: int) -> tuple[Any, int]:
    width = 4 if code in _COMPOUND_4 else 1
    size = _unsigned(data, pos, width)
    count = _unsigned(data, pos + width, width)
    start = pos + 2 * width
    end = pos + width + size
    if end > len(data) or end < start or count > MAX_ITEMS:
        raise CodecError("A container is longer than the data.")
    if code in (0xC0, 0xD0):
        items, cursor = _read_items(data, start, count, depth)
    elif code in (0xC1, 0xD1):
        items, cursor = _read_map(data, start, count, depth)
    else:
        items, cursor = _read_array(data, start, count, depth)
    if cursor != end:
        raise CodecError("A container does not match its size.")
    return items, end


def _read_items(data: bytes, pos: int, count: int, depth: int) -> tuple[list[Any], int]:
    items: list[Any] = []
    for _ in range(count):
        item, pos = _value(data, pos, depth + 1)
        items.append(item)
    return items, pos


def _read_map(data: bytes, pos: int, count: int, depth: int) -> tuple[dict[Any, Any], int]:
    if count % 2:
        raise CodecError("A map has a key without a value.")
    result: dict[Any, Any] = {}
    for _ in range(count // 2):
        key, pos = _value(data, pos, depth + 1)
        item, pos = _value(data, pos, depth + 1)
        try:
            result[key] = item
        except TypeError as error:
            raise CodecError("A map key cannot be a list or a map.") from error
    return result, pos


def _read_array(data: bytes, pos: int, count: int, depth: int) -> tuple[Array, int]:
    code = _take(data, pos, 1)[0]
    pos += 1
    items: list[Any] = []
    for _ in range(count):
        item, pos = _body(code, data, pos, depth + 1)
        items.append(item)
    return Array(items, code), pos


# Messages


def decode_message(payload: bytes) -> Message:
    """Reads the sections of a message. The payload is kept by the caller as it was sent."""
    message = Message()
    for section in decode_all(payload):
        if not isinstance(section, Described):
            raise CodecError("A message section is not described.")
        if not isinstance(section.descriptor, int):
            raise CodecError("A message section has no numeric descriptor.")
        _add_section(message, int(section.descriptor), section.value)
    return message


def _add_section(message: Message, code: int, value: Any) -> None:
    if code == 0x70:
        message.header = _named(value, HEADER_FIELDS)
    elif code == 0x73:
        message.properties = _named(value, PROPERTY_FIELDS)
    elif code == 0x75:
        if not isinstance(value, bytes):
            raise CodecError("A data section is not binary.")
        message.data.append(value)
    elif code == 0x76:
        if not isinstance(value, list):
            raise CodecError("A sequence section is not a list.")
        message.sequence = value
    elif code == 0x77:
        message.value = value
    elif code in (0x71, 0x72, 0x74, 0x78):
        _add_map(message, code, value)
    else:
        raise CodecError(f"Unknown message section 0x{code:02x}.")


def _add_map(message: Message, code: int, value: Any) -> None:
    if not isinstance(value, dict):
        raise CodecError("A message section is not a map.")
    target = {0x71: "delivery_annotations", 0x72: "annotations", 0x74: "application"}
    setattr(message, target.get(code, "footer"), value)


def _named(value: Any, names: tuple[str, ...]) -> dict[str, Any]:
    if not isinstance(value, list) or len(value) > len(names):
        raise CodecError("A message section does not match its fields.")
    return {name: item for name, item in zip(names, value, strict=False) if item is not None}


def encode_message(message: Message) -> bytes:
    """Writes the sections that have content, in the order the spec gives."""
    parts = [
        _section(0x70, _unnamed(HEADER_FIELDS, message.header)),
        _section(0x71, message.delivery_annotations or None),
        _section(0x72, message.annotations or None),
        _section(0x73, _unnamed(PROPERTY_FIELDS, message.properties)),
        _section(0x74, message.application or None),
    ]
    parts.extend(encode(Described(ULong(0x75), chunk)) for chunk in message.data)
    if message.value is not None:
        parts.append(encode(Described(ULong(0x77), message.value)))
    if message.sequence is not None:
        parts.append(encode(Described(ULong(0x76), message.sequence)))
    parts.append(_section(0x78, message.footer or None))
    return b"".join(part for part in parts if part)


def _unnamed(names: tuple[str, ...], values: dict[str, Any]) -> list[Any] | None:
    items = [values.get(name) for name in names]
    while items and items[-1] is None:
        items.pop()
    return items or None


def _section(code: int, value: Any) -> bytes:
    if value is None or value == {}:
        return b""
    return encode(Described(ULong(code), value))


__all__ = [
    "Array",
    "CodecError",
    "Described",
    "Message",
    "Opaque",
    "Symbol",
    "Timestamp",
    "UByte",
    "UInt",
    "ULong",
    "UShort",
    "decode_all",
    "decode_message",
    "decode_value",
    "encode",
    "encode_message",
]


# Raw sections: a message is changed in some sections and the rest is copied as it was sent.

# Where each section goes in a message, as the spec orders them. Body sections keep their order.
_RANK = {0x70: 0, 0x71: 1, 0x72: 2, 0x73: 3, 0x74: 4, 0x75: 5, 0x76: 5, 0x77: 5, 0x78: 6}


def split_sections(payload: bytes) -> list[tuple[int, bytes]]:
    """Cuts an encoded message into its sections, each with its code and its raw bytes."""
    found: list[tuple[int, bytes]] = []
    at = 0
    while at < len(payload):
        if payload[at] != 0x00:
            raise CodecError("A message section is not described.")
        descriptor, _ = decode_value(payload, at + 1)
        _, end = decode_value(payload, at)
        if not isinstance(descriptor, int):
            raise CodecError("A message section has no numeric descriptor.")
        found.append((int(descriptor), payload[at:end]))
        at = end
    return found


def restamp(
    payload: bytes,
    *,
    header: dict[str, Any] | None = None,
    delivery: dict[str, Any] | None = None,
    annotations: dict[str, Any] | None = None,
    application: dict[str, Any] | None = None,
) -> bytes:
    """Merges values into the header, delivery annotations, message annotations and application
    properties of a message. Every other section is copied byte for byte, so a body stays as sent.
    """
    wanted = {0x70: header, 0x71: delivery, 0x72: annotations, 0x74: application}
    parts: list[tuple[int, bytes]] = []
    present: set[int] = set()
    for code, raw in split_sections(payload):
        if wanted.get(code):
            raw = _edit(code, raw, wanted[code] or {})
            present.add(code)
        parts.append((_RANK.get(code, 5), raw))
    for code, extra in wanted.items():
        if extra and code not in present:
            parts.append((_RANK[code], encode_message(_only(code, extra))))
    # A stable sort keeps the body sections in the order they were sent.
    parts.sort(key=lambda part: part[0])
    return b"".join(raw for _, raw in parts)


def _edit(code: int, raw: bytes, extra: dict[str, Any]) -> bytes:
    if code in (0x71, 0x72, 0x74):
        return _edit_map(raw, extra)
    message = decode_message(raw)
    target = _target(message, code)
    target.update(extra)
    return encode_message(message)


def _edit_map(raw: bytes, extra: dict[str, Any]) -> bytes:
    """Sets the named entries of a map section. Every other entry keeps the bytes it was sent
    with, so a float or a small long stays that type."""
    descriptor_end = decode_value(raw, 1)[1]
    entries = _map_entries(raw, descriptor_end)
    body = bytearray()
    pairs = 0
    done: set[str] = set()
    for key, key_raw, value_raw in entries:
        if key in extra:
            body += key_raw + encode(extra[key])
            done.add(key)
        else:
            body += key_raw + value_raw
        pairs += 1
    for key, value in extra.items():
        if key not in done:
            body += encode(key) + encode(value)
            pairs += 1
    return b"\x00" + raw[1:descriptor_end] + _compound(2 * pairs, bytes(body), 0xC1, 0xD1)


def _map_entries(data: bytes, at: int) -> list[tuple[Any, bytes, bytes]]:
    """The entries of a map at `at`: each key, with the raw bytes of its key and of its value."""
    code = _take(data, at, 1)[0]
    if code not in (0xC1, 0xD1):
        raise CodecError("A message section is not a map.")
    width = 1 if code == 0xC1 else 4
    count = _unsigned(data, at + 1 + width, width)
    entries: list[tuple[Any, bytes, bytes]] = []
    pos = at + 1 + 2 * width
    for _ in range(count // 2):
        key, key_end = decode_value(data, pos)
        value_end = decode_value(data, key_end)[1]
        entries.append((key, data[pos:key_end], data[key_end:value_end]))
        pos = value_end
    return entries


def _only(code: int, values: dict[str, Any]) -> Message:
    message = Message()
    _target(message, code).update(values)
    return message


def _target(message: Message, code: int) -> dict[str, Any]:
    if code == 0x70:
        return message.header
    if code == 0x71:
        return message.delivery_annotations
    if code == 0x72:
        return message.annotations
    return message.application
