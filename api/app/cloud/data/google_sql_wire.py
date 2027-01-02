"""The proto format of SQL answers: the schema, the rows in batches, and the CRC32C of each batch.

A batch is a serialized ProtoRows message: a list of Values, where every N values are one row and N
is the number of columns in the schema. The batch is sent as bytes in a PartialResultSet with the
CRC32C of those bytes, and a resume token; the client yields rows only after a non-empty token.
The wire encoding is written by hand here (field numbers from the Bigtable data proto), so the
server needs no protobuf runtime for it. Sources are in docs/cloud/data-google.md.
"""

import base64
from typing import Any

from app.cloud.data.google_sql_eval import BOOL, BYTES, INT64, NULL, STRING, TIMESTAMP

# The field number of each Value kind (google/bigtable/v2/data.proto, message Value).
# bytes_value, string_value, int_value, bool_value and timestamp_value of a Value. The raw_* fields
# are for AddToCell only: the official client refuses them in a query result.
VALUE_FIELD = {BYTES: 2, STRING: 3, INT64: 6, BOOL: 10, TIMESTAMP: 12}
ROWS_FIELD = 2  # ProtoRows.values
MAX_BATCH_BYTES = 1_000_000
TYPE_JSON: dict[str, dict[str, Any]] = {
    BYTES: {"bytesType": {"encoding": {"raw": {}}}},
    STRING: {"stringType": {"encoding": {"utf8Bytes": {}}}},
    INT64: {"int64Type": {"encoding": {"bigEndianBytes": {}}}},
    BOOL: {"boolType": {}},
    TIMESTAMP: {"timestampType": {"encoding": {"unixMicrosInt64": {"bigEndianBytes": {}}}}},
}
_CRC_TABLE = []
for _index in range(256):
    _crc = _index
    for _ in range(8):
        _crc = (_crc >> 1) ^ 0x82F63B78 if _crc & 1 else _crc >> 1
    _CRC_TABLE.append(_crc)


def crc32c(data: bytes) -> int:
    """The Castagnoli CRC32C of the bytes, as the batch checksum is defined."""
    crc = 0xFFFFFFFF
    for byte in data:
        crc = _CRC_TABLE[(crc ^ byte) & 0xFF] ^ (crc >> 8)
    return crc ^ 0xFFFFFFFF


def _varint(number: int) -> bytes:
    """A varint of a 64-bit value; a negative number is sent as its 64-bit two's complement."""
    number &= (1 << 64) - 1
    out = bytearray()
    while True:
        byte = number & 0x7F
        number >>= 7
        if number:
            out.append(byte | 0x80)
        else:
            out.append(byte)
            return bytes(out)


def _field(number: int, wire: int, payload: bytes) -> bytes:
    tag = _varint((number << 3) | wire)
    if wire == 2:
        return tag + _varint(len(payload)) + payload
    return tag + payload


def encode_value(kind: str, value: Any) -> bytes:
    """One Value message. A NULL is an empty message, which is how the proto form has no value."""
    if kind == NULL or value is None:
        return b""
    field = VALUE_FIELD[kind]
    if kind == BYTES:
        return _field(field, 2, bytes(value))
    if kind == STRING:
        return _field(field, 2, str(value).encode())
    if kind == BOOL:
        return _field(field, 0, _varint(1 if value else 0))
    if kind == TIMESTAMP:
        return _field(field, 2, _timestamp(int(value)))
    return _field(field, 0, _varint(int(value)))


def _timestamp(micros: int) -> bytes:
    """A google.protobuf.Timestamp: whole seconds, and the rest in nanoseconds, never negative."""
    seconds, rest = divmod(micros, 1_000_000)
    return _field(1, 0, _varint(seconds)) + _field(2, 0, _varint(rest * 1000))


def encode_rows(rows: list[list[tuple[str, Any]]]) -> bytes:
    """The ProtoRows bytes of rows, each row's values in column order."""
    out = bytearray()
    for row in rows:
        for kind, value in row:
            out += _field(ROWS_FIELD, 2, encode_value(kind, value))
    return bytes(out)


def row_size(row: list[tuple[str, Any]]) -> int:
    """The bytes one row adds to a batch, counting each value's length prefix."""
    return sum(len(encode_value(kind, value)) + 2 for kind, value in row)


def schema_json(columns: list[tuple[str, str]]) -> dict[str, Any]:
    """The ResultSetMetadata of a query, in its JSON form: each column's name and type."""
    return {
        "protoSchema": {
            "columns": [
                {"name": name, "type": TYPE_JSON[kind if kind != NULL else BYTES]}
                for name, kind in columns
            ]
        }
    }


def partial_json(batch: list[list[tuple[str, Any]]], token: bytes) -> dict[str, Any]:
    """One PartialResultSet of a batch: its bytes, their CRC32C, and the resume token."""
    data = encode_rows(batch)
    return {
        "protoRowsBatch": {"batchData": base64.b64encode(data).decode()},
        "batchChecksum": crc32c(data),
        "resumeToken": base64.b64encode(token).decode(),
        "reset": False,
    }


def resume_token(row_key: bytes) -> bytes:
    """The token after a batch: the key of the last source row it covers, so a retry skips it."""
    return b"k:" + row_key.hex().encode()


def parse_resume(token: bytes) -> bytes | None:
    """The row key a resume token names, or None for an empty token (start from the beginning)."""
    if not token:
        return None
    if not token.startswith(b"k:"):
        raise ValueError("not a resume token of this server")
    return bytes.fromhex(token[2:].decode())
