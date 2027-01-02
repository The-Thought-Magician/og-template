"""The limits and the damaged messages of NSON, and the UTC text of timestamps. Each message that
the Borneo client could send wrong is built here by hand, so the reader is checked against bytes
it did not write itself. No database is needed."""

import struct
from datetime import UTC, datetime, timedelta, timezone

import pytest

from app.cloud.data import oracle_nson as nson
from app.cloud.data.oracle_nson import NsonError


def sorted_bytes(number: int) -> bytes:
    writer = nson.Writer()
    writer.packed(number)
    return writer.result()


def wrap(inner: bytes) -> bytes:
    """One NSON array holding one value, with its size and its count written in front."""
    return bytes([nson.T_ARRAY]) + struct.pack(">ii", len(inner) + 4, 1) + inner


def test_a_timestamp_is_written_as_utc_text_without_a_fraction_when_it_has_none() -> None:
    moment = datetime(2027, 1, 1, 0, 0, 0, tzinfo=UTC)
    encoded = nson.encode(moment)
    assert encoded[0] == nson.T_TIMESTAMP
    assert b"2027-01-01T00:00:00Z" in encoded
    assert nson.decode(encoded) == moment


def test_a_timestamp_with_another_zone_is_written_in_utc() -> None:
    zone = timezone(timedelta(hours=5, minutes=30))
    encoded = nson.encode(datetime(2027, 1, 1, 12, 0, 0, tzinfo=zone))
    assert b"2027-01-01T06:30:00Z" in encoded


def test_a_timestamp_with_no_zone_is_written_as_if_it_were_utc() -> None:
    encoded = nson.encode(datetime(2027, 1, 1, 12, 0, 0))
    assert b"2027-01-01T12:00:00Z" in encoded
    assert nson.decode(encoded) == datetime(2027, 1, 1, 12, 0, 0, tzinfo=UTC)


def test_a_timestamp_with_a_zone_and_a_fraction_keeps_the_fraction() -> None:
    moment = datetime(2027, 1, 1, 12, 30, 5, 250000, tzinfo=UTC)
    assert b"2027-01-01T12:30:05.25Z" in nson.encode(moment)


def test_a_list_with_more_items_than_the_limit_is_refused() -> None:
    with pytest.raises(NsonError, match="more items than the limit"):
        nson.encode([0] * (nson.MAX_ITEMS + 1))


def test_a_map_with_a_name_that_is_not_text_is_refused() -> None:
    with pytest.raises(NsonError, match="name that is not text"):
        nson.encode({1: "x"})


def test_a_text_longer_than_the_limit_is_refused_when_written() -> None:
    with pytest.raises(NsonError, match="longer than the limit"):
        nson.encode("a" * (nson.MAX_TEXT + 1))


def test_a_text_longer_than_the_limit_is_refused_when_read() -> None:
    damaged = bytes([nson.T_STRING]) + sorted_bytes(nson.MAX_TEXT + 1)
    with pytest.raises(NsonError, match="longer than the limit"):
        nson.decode(damaged)


def test_a_text_with_a_negative_length_is_refused() -> None:
    with pytest.raises(NsonError, match="negative length"):
        nson.decode(bytes([nson.T_STRING]) + sorted_bytes(-2))


def test_a_byte_string_with_a_negative_length_is_refused() -> None:
    with pytest.raises(NsonError, match="negative length"):
        nson.decode(bytes([nson.T_BINARY]) + sorted_bytes(-2))


def test_a_byte_string_with_no_length_reads_back_as_none() -> None:
    assert nson.decode(bytes([nson.T_BINARY]) + sorted_bytes(-1)) is None


def test_a_message_that_stops_inside_a_number_is_refused() -> None:
    with pytest.raises(NsonError, match="ends inside a number"):
        nson.decode(bytes([nson.T_INTEGER]))


def test_a_timestamp_with_no_text_is_refused() -> None:
    with pytest.raises(NsonError, match="timestamp in the message is empty"):
        nson.decode(bytes([nson.T_TIMESTAMP]) + sorted_bytes(-1))


def test_a_timestamp_text_that_is_not_a_date_is_refused() -> None:
    writer = nson.Writer()
    writer.text("not a date")
    with pytest.raises(NsonError, match="is not a date"):
        nson.decode(bytes([nson.T_TIMESTAMP]) + writer.result())


def test_a_number_text_that_is_not_a_number_is_refused() -> None:
    writer = nson.Writer()
    writer.text("twelve")
    with pytest.raises(NsonError, match="not a number"):
        nson.decode(bytes([nson.T_NUMBER]) + writer.result())


def test_a_message_nested_exactly_to_the_limit_reads_back() -> None:
    value = bytes([nson.T_NULL])
    for _ in range(nson.MAX_DEPTH):
        value = wrap(value)
    assert nson.decode(value) is not None


def test_a_message_nested_past_the_limit_is_refused() -> None:
    value = bytes([nson.T_NULL])
    for _ in range(nson.MAX_DEPTH + 1):
        value = wrap(value)
    with pytest.raises(NsonError, match="nests deeper than the limit"):
        nson.decode(value)


def test_a_map_that_is_not_as_long_as_it_says_is_refused() -> None:
    damaged = bytes([nson.T_MAP]) + struct.pack(">ii", 5, 0) + b"\x00"
    with pytest.raises(NsonError, match="map in the message is not as long"):
        nson.decode(damaged)


def test_a_list_that_is_not_as_long_as_it_says_is_refused() -> None:
    damaged = bytes([nson.T_ARRAY]) + struct.pack(">ii", 5, 0) + b"\x00"
    with pytest.raises(NsonError, match="list in the message is not as long"):
        nson.decode(damaged)


def test_a_map_that_claims_more_bytes_than_the_message_holds_is_refused() -> None:
    damaged = bytes([nson.T_MAP]) + struct.pack(">ii", 104, 0)
    with pytest.raises(NsonError, match="bad size"):
        nson.decode(damaged)


def test_a_map_with_a_missing_name_is_refused() -> None:
    writer = nson.Writer()
    writer.text(None)
    entry = writer.result() + bytes([nson.T_NULL])
    damaged = bytes([nson.T_MAP]) + struct.pack(">ii", 4 + len(entry), 1) + entry
    with pytest.raises(NsonError, match="missing name"):
        nson.decode(damaged)
