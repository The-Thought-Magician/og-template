"""NSON, the binary value format that the Borneo client sends to Oracle NoSQL (serial version 4).

The layout follows Borneo 5.6.1: `nson.py` (maps, arrays, scalars), `serdeutil.py` (strings,
lengths, the type codes) and `common.py` (the sorted packed integers). Every length is checked
before any byte is read, so a damaged message is refused with a sentence and never reads past its
end. Python values map to NSON types this way: dict to MAP, list to ARRAY, str to STRING, bool to
BOOLEAN, int to INTEGER (LONG when it does not fit 32 bits), float to DOUBLE, bytes to BINARY,
Decimal to NUMBER, datetime to TIMESTAMP, None to NULL. `Long` forces a LONG, for the fields the
client reads as long.
"""

import struct
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import Decimal, InvalidOperation

T_ARRAY = 0
T_BINARY = 1
T_BOOLEAN = 2
T_DOUBLE = 3
T_INTEGER = 4
T_LONG = 5
T_MAP = 6
T_STRING = 7
T_TIMESTAMP = 8
T_NUMBER = 9
T_JSON_NULL = 10
T_NULL = 11
T_EMPTY = 12

MAX_DEPTH = 32
MAX_ITEMS = 100_000
MAX_TEXT = 4 * 1024 * 1024
INT_MIN, INT_MAX = -(2**31), 2**31 - 1
LONG_MIN, LONG_MAX = -(2**63), 2**63 - 1


class NsonError(ValueError):
    """A message that is not valid NSON. The text is a plain sentence for the client."""


class Long(int):
    """An integer that is sent as a LONG even when it is small."""


@dataclass(frozen=True)
class Special:
    """A value that has no Python counterpart of its own: JSON null or an empty value."""

    code: int


JSON_NULL = Special(T_JSON_NULL)
EMPTY = Special(T_EMPTY)


# The sorted packed integer of borneo common.py: one byte for -119..120, otherwise a length byte
# and the bytes of the value, so that the encoded bytes keep the order of the numbers.
def _sorted(value: int, width: int) -> bytes:
    if value < -119:
        adjusted = value + 119
        body = [
            (adjusted >> (8 * p)) & 0xFF
            for p in range(width - 1, -1, -1)
            if p == 0 or (adjusted >> (8 * p)) != -1
        ]
        first = 0x08 - len(body)
    elif value > 120:
        adjusted = value - 121
        body = [
            (adjusted >> (8 * p)) & 0xFF
            for p in range(width - 1, -1, -1)
            if p == 0 or (adjusted >> (8 * p)) != 0
        ]
        first = 0xF7 + len(body)
    else:
        return bytes([(value + 127) & 0xFF])
    return bytes([first & 0xFF, *body])


def _read_sorted(data: bytes, pos: int, width: int) -> tuple[int, int]:
    """Reads one sorted packed integer at `pos` and returns it with the position after it."""
    if pos >= len(data):
        raise NsonError("The message ends inside a number.")
    first = data[pos]
    if 8 <= first <= 0xF7:
        return first - 127, pos + 1
    negative = first < 8
    count = 8 - first if negative else first - 0xF7
    if count > width or pos + 1 + count > len(data):
        raise NsonError("A number in the message is longer than its type allows.")
    value = -1 if negative else 0
    for byte in data[pos + 1 : pos + 1 + count]:
        value = (value << 8) | byte
    return (value - 119 if negative else value + 121), pos + 1 + count


def _int_type(value: int) -> int:
    if INT_MIN <= value <= INT_MAX:
        return T_INTEGER
    if LONG_MIN <= value <= LONG_MAX:
        return T_LONG
    raise NsonError("A whole number in the message is too big for a long.")


def _iso(value: datetime) -> str:
    """The timestamp text of borneo serdeutil.py: UTC, with microseconds only when they are set."""
    if value.tzinfo is not None:
        value = value.astimezone(UTC)
    text = value.strftime("%Y-%m-%dT%H:%M:%S")
    if value.microsecond:
        text += "." + f"{value.microsecond:06d}".rstrip("0")
    return text + "Z"


def _parse_iso(text: str) -> datetime:
    try:
        when = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        raise NsonError("A timestamp in the message is not a date.") from None
    # The client always writes UTC; a text with no zone is read as UTC too, not as local time.
    return when.replace(tzinfo=UTC) if when.tzinfo is None else when.astimezone(UTC)


class Writer:
    """Appends NSON to a bytearray. A map or array is written with its byte count in front."""

    def __init__(self) -> None:
        self.out = bytearray()

    def result(self) -> bytes:
        return bytes(self.out)

    def full_int(self, value: int) -> None:
        self.out += struct.pack(">i", value)

    def packed(self, value: int, width: int = 4) -> None:
        self.out += _sorted(value, width)

    def text(self, value: str | None) -> None:
        """A string without its type byte: a length, then the UTF-8 bytes (-1 for none)."""
        if value is None:
            self.packed(-1)
            return
        raw = value.encode("utf-8")
        if len(raw) > MAX_TEXT:
            raise NsonError("A text in the message is longer than the limit.")
        self.packed(len(raw))
        self.out += raw

    def blob(self, value: bytes | None) -> None:
        if value is None:
            self.packed(-1)
            return
        self.packed(len(value))
        self.out += value

    def value(self, value: object, depth: int = 0) -> None:
        if depth > MAX_DEPTH:
            raise NsonError("The message nests deeper than the limit.")
        self.out.append(self._type_of(value))
        self._body(value, depth)

    def _type_of(self, value: object) -> int:
        if value is None:
            return T_NULL
        if isinstance(value, Special):
            return value.code
        if isinstance(value, bool):
            return T_BOOLEAN
        if isinstance(value, Long):
            return T_LONG
        if isinstance(value, int):
            return _int_type(value)
        if isinstance(value, float):
            return T_DOUBLE
        if isinstance(value, str):
            return T_STRING
        if isinstance(value, (bytes, bytearray)):
            return T_BINARY
        if isinstance(value, datetime):
            return T_TIMESTAMP
        if isinstance(value, Decimal):
            return T_NUMBER
        if isinstance(value, dict):
            return T_MAP
        if isinstance(value, list):
            return T_ARRAY
        raise NsonError("A value in the reply has no NSON type.")

    def _body(self, value: object, depth: int) -> None:
        if value is None or isinstance(value, Special):
            return
        if isinstance(value, bool):
            self.out.append(1 if value else 0)
        elif isinstance(value, int):
            self.packed(value, 8 if isinstance(value, Long) or _int_type(value) == T_LONG else 4)
        elif isinstance(value, float):
            self.out += struct.pack(">d", value)
        elif isinstance(value, str):
            self.text(value)
        elif isinstance(value, (bytes, bytearray)):
            self.blob(bytes(value))
        elif isinstance(value, datetime):
            self.text(_iso(value))
        elif isinstance(value, Decimal):
            self.text(str(value))
        elif isinstance(value, dict):
            self._container(T_MAP, value.items(), len(value), depth)
        else:
            # value() has checked the type already, so the only other value left is a list.
            assert isinstance(value, list)
            self._container(T_ARRAY, enumerate(value), len(value), depth)

    def _container(
        self, _kind: int, items: Iterable[tuple[object, object]], count: int, depth: int
    ) -> None:
        if count > MAX_ITEMS:
            raise NsonError("A map or list in the reply has more items than the limit.")
        start = len(self.out)
        self.out += b"\x00\x00\x00\x00\x00\x00\x00\x00"
        for key, item in items:
            if _kind == T_MAP:
                if not isinstance(key, str):
                    raise NsonError("A map in the reply has a name that is not text.")
                self.text(key)
            self.value(item, depth + 1)
        struct.pack_into(">ii", self.out, start, len(self.out) - start - 4, count)


class Reader:
    """Reads NSON from bytes, checking each length against the bytes that are left."""

    def __init__(self, data: bytes, pos: int = 0) -> None:
        self.data = data
        self.pos = pos

    def done(self) -> bool:
        return self.pos == len(self.data)

    def take(self, count: int) -> bytes:
        if count < 0 or self.pos + count > len(self.data):
            raise NsonError("The message ends before its content does.")
        chunk = self.data[self.pos : self.pos + count]
        self.pos += count
        return chunk

    def byte(self) -> int:
        return self.take(1)[0]

    def full_int(self) -> int:
        return struct.unpack(">i", self.take(4))[0]

    def packed(self, width: int = 4) -> int:
        value, self.pos = _read_sorted(self.data, self.pos, width)
        return value

    def text(self) -> str | None:
        length = self.packed()
        if length < -1:
            raise NsonError("A text in the message has a negative length.")
        if length == -1:
            return None
        if length > MAX_TEXT:
            raise NsonError("A text in the message is longer than the limit.")
        try:
            return self.take(length).decode("utf-8")
        except UnicodeDecodeError:
            raise NsonError("A text in the message is not UTF-8.") from None

    def blob(self) -> bytes | None:
        length = self.packed()
        if length < -1:
            raise NsonError("A byte string in the message has a negative length.")
        return None if length == -1 else self.take(length)

    def value(self, depth: int = 0) -> object:
        if depth > MAX_DEPTH:
            raise NsonError("The message nests deeper than the limit.")
        kind = self.byte()
        if kind == T_MAP:
            return self._map(depth)
        if kind == T_ARRAY:
            return self._array(depth)
        return self._scalar(kind)

    def _scalar(self, kind: int) -> object:
        readers = {
            T_BINARY: lambda: self.blob(),
            T_BOOLEAN: lambda: bool(self.byte()),
            T_DOUBLE: lambda: struct.unpack(">d", self.take(8))[0],
            T_INTEGER: lambda: self.packed(4),
            T_LONG: lambda: self.packed(8),
            T_STRING: lambda: self.text(),
            T_TIMESTAMP: lambda: _parse_iso(self._required_text()),
            T_NUMBER: lambda: self._number(),
            T_JSON_NULL: lambda: JSON_NULL,
            T_NULL: lambda: None,
            T_EMPTY: lambda: EMPTY,
        }
        if kind not in readers:
            raise NsonError("The message holds a value type that is not known.")
        return readers[kind]()

    def _required_text(self) -> str:
        text = self.text()
        if text is None:
            raise NsonError("A timestamp in the message is empty.")
        return text

    def _number(self) -> Decimal:
        try:
            return Decimal(self._required_text())
        except InvalidOperation:
            raise NsonError("A number in the message is not a number.") from None

    def _header(self) -> tuple[int, int]:
        total = self.full_int()
        count = self.full_int()
        if total < 4 or count < 0 or count > MAX_ITEMS or total - 4 > len(self.data) - self.pos:
            raise NsonError("A map or list in the message has a bad size.")
        return total - 4, count

    def _map(self, depth: int) -> dict[str, object]:
        size, count = self._header()
        end = self.pos + size
        result: dict[str, object] = {}
        for _ in range(count):
            key = self.text()
            if key is None:
                raise NsonError("A map in the message has a missing name.")
            # A name sent twice keeps its later value: the Borneo client sends one so.
            result[key] = self.value(depth + 1)
        if self.pos != end:
            raise NsonError("A map in the message is not as long as it says.")
        return result

    def _array(self, depth: int) -> list[object]:
        size, count = self._header()
        end = self.pos + size
        items = [self.value(depth + 1) for _ in range(count)]
        if self.pos != end:
            raise NsonError("A list in the message is not as long as it says.")
        return items


def encode(value: object) -> bytes:
    """One NSON value, as bytes."""
    writer = Writer()
    writer.value(value)
    return writer.result()


def decode(data: bytes) -> object:
    """One NSON value that takes all of `data`."""
    reader = Reader(data)
    value = reader.value()
    if not reader.done():
        raise NsonError("The message has bytes after its end.")
    return value
