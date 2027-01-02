"""The proto form of SQL answers, with no database: each kind of value has its field number and
wire type, a row is one value after another, a batch's checksum is the CRC32C of its bytes, and a
resume token names the row key it follows, or is refused when it is not this server's."""

import base64

import pytest
from google.protobuf.timestamp_pb2 import Timestamp

from app.cloud.data import google_sql_wire as wire
from app.cloud.data.google_sql_eval import BOOL, BYTES, INT64, NULL, STRING, TIMESTAMP


def test_a_string_is_utf8_in_field_three() -> None:
    assert wire.encode_value(STRING, "hé") == b"\x1a\x03h\xc3\xa9"


def test_an_integer_is_a_varint_in_field_six() -> None:
    assert wire.encode_value(INT64, 2) == b"\x30\x02"
    assert len(wire.encode_value(INT64, -1)) == 11  # tag plus a 10-byte two's complement varint


def test_a_bool_is_a_varint_of_one_or_zero_in_field_ten() -> None:
    assert wire.encode_value(BOOL, True) == b"\x50\x01"
    assert wire.encode_value(BOOL, False) == b"\x50\x00"


@pytest.mark.parametrize("micros", [0, 5, 1_500_000, -1])
def test_a_timestamp_is_a_timestamp_message_in_field_twelve(micros: int) -> None:
    encoded = wire.encode_value(TIMESTAMP, micros)
    assert encoded[0] == (12 << 3) | 2
    assert encoded[1] == len(encoded) - 2
    assert Timestamp.FromString(encoded[2:]).ToMicroseconds() == micros


def test_bytes_are_in_field_two() -> None:
    assert wire.encode_value(BYTES, b"ab") == b"\x12\x02ab"


def test_a_null_or_a_missing_value_is_an_empty_message() -> None:
    assert wire.encode_value(NULL, None) == b""
    assert wire.encode_value(STRING, None) == b""


def test_a_row_is_each_value_in_order_in_field_two() -> None:
    row = [(STRING, "a"), (INT64, 2)]
    assert wire.encode_rows([row]) == b"\x12\x03\x1a\x01a" + b"\x12\x02\x30\x02"


def test_the_size_of_a_row_is_the_bytes_it_adds_to_a_batch() -> None:
    row = [(STRING, "abc"), (NULL, None), (BOOL, True)]
    assert wire.row_size(row) == len(wire.encode_rows([row]))


def test_the_schema_gives_each_column_its_name_and_a_type() -> None:
    schema = wire.schema_json([("k", BYTES), ("n", NULL)])
    columns = schema["protoSchema"]["columns"]
    assert [c["name"] for c in columns] == ["k", "n"]
    assert columns[1]["type"] == wire.TYPE_JSON[BYTES]


def test_a_batch_carries_its_bytes_their_checksum_and_the_resume_token() -> None:
    batch = [[(STRING, "x")]]
    part = wire.partial_json(batch, b"k:01")
    data = base64.b64decode(part["protoRowsBatch"]["batchData"])
    assert data == wire.encode_rows(batch)
    assert part["batchChecksum"] == wire.crc32c(data)
    assert base64.b64decode(part["resumeToken"]) == b"k:01"
    assert part["reset"] is False


def test_a_resume_token_names_the_key_it_follows_and_round_trips() -> None:
    key = b"\x01\xff user"
    assert wire.parse_resume(wire.resume_token(key)) == key


def test_an_empty_resume_token_starts_from_the_beginning() -> None:
    assert wire.parse_resume(b"") is None


def test_a_resume_token_of_another_server_is_refused() -> None:
    with pytest.raises(ValueError, match="not a resume token"):
        wire.parse_resume(b"zz:00")
