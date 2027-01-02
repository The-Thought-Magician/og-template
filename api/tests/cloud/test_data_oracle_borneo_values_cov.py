"""The values of a Borneo row as the store keeps them, and back: every kind of value, and each
column type read back from its stored JSON as the client reads it. No database is needed."""

import base64
import time
from collections.abc import Iterator
from datetime import UTC, datetime
from decimal import Decimal

import pytest

from app.cloud.data.oracle_borneo_values import row_to_nson, to_json, to_nson
from app.cloud.data.oracle_nson import EMPTY, JSON_NULL, Long, NsonError
from app.cloud.data.oracle_sql import TypeSpec


@pytest.fixture
def server_zone(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """The server runs in India time, so a text with no zone would shift if read as local time."""
    monkeypatch.setenv("TZ", "Asia/Kolkata")
    time.tzset()
    yield
    monkeypatch.undo()
    time.tzset()


def test_a_json_null_and_an_empty_value_both_become_null() -> None:
    assert to_json(JSON_NULL) is None
    assert to_json(EMPTY) is None
    assert to_json(None) is None


def test_a_decimal_becomes_a_float_and_a_long_becomes_an_int() -> None:
    assert to_json(Decimal("1.5")) == 1.5
    assert isinstance(to_json(Decimal("1.5")), float)
    assert to_json(Long(7)) == 7
    assert type(to_json(Long(7))) is int


def test_bytes_become_base64_text_whatever_their_type() -> None:
    assert to_json(b"\x00\xff") == "AP8="
    assert to_json(bytearray(b"ab")) == "YWI="


def test_a_timestamp_becomes_utc_text_with_milliseconds() -> None:
    moment = datetime(2027, 1, 1, 12, 30, 5, 250000, tzinfo=UTC)
    assert to_json(moment) == "2027-01-01T12:30:05.250Z"


def test_nested_maps_and_lists_are_converted_inside_out() -> None:
    value = {"a": [1, Decimal("2"), b"x"], "b": {"c": JSON_NULL}}
    assert to_json(value) == {"a": [1, 2.0, "eA=="], "b": {"c": None}}


def test_a_value_with_no_store_type_is_refused_in_a_sentence() -> None:
    with pytest.raises(NsonError, match="has no type the store can keep"):
        to_json(object())


def test_a_null_or_a_column_with_no_type_passes_through_unchanged() -> None:
    assert to_nson(None, TypeSpec("STRING")) is None
    assert to_nson("kept", None) == "kept"


def test_a_stored_timestamp_is_read_back_as_a_utc_date() -> None:
    value = to_nson("2027-01-01T12:30:05.250Z", TypeSpec("TIMESTAMP", (3,)))
    assert value == datetime(2027, 1, 1, 12, 30, 5, 250000, tzinfo=UTC)


def test_a_stored_timestamp_with_no_zone_is_read_as_utc_not_local_time(
    server_zone: None,
) -> None:
    value = to_nson("2027-01-01T00:00:00", TypeSpec("TIMESTAMP"))
    assert value == datetime(2027, 1, 1, 0, 0, 0, tzinfo=UTC)


def test_a_stored_timestamp_that_is_not_a_date_is_refused() -> None:
    with pytest.raises(NsonError, match="is not a date"):
        to_nson("yesterday", TypeSpec("TIMESTAMP"))


def test_stored_binary_text_is_read_back_as_bytes() -> None:
    encoded = base64.b64encode(b"hi").decode()
    assert to_nson(encoded, TypeSpec("BINARY")) == b"hi"
    assert to_nson(encoded, TypeSpec("FIXED_BINARY", (2,))) == b"hi"


def test_a_long_column_reads_back_as_a_long_but_a_boolean_does_not() -> None:
    value = to_nson(5, TypeSpec("LONG"))
    assert isinstance(value, Long) and value == 5
    assert to_nson(True, TypeSpec("LONG")) is True


def test_an_array_reads_back_each_item_with_its_own_type() -> None:
    spec = TypeSpec("ARRAY", (TypeSpec("TIMESTAMP"),))
    values = to_nson(["2027-01-01T00:00:00Z"], spec)
    assert values == [datetime(2027, 1, 1, tzinfo=UTC)]


def test_a_map_reads_back_each_value_with_its_own_type() -> None:
    spec = TypeSpec("MAP", (TypeSpec("BINARY"),))
    assert to_nson({"k": base64.b64encode(b"hi").decode()}, spec) == {"k": b"hi"}


def test_a_record_reads_back_each_field_by_its_name_and_keeps_unknown_fields() -> None:
    spec = TypeSpec("RECORD", (("when", TypeSpec("TIMESTAMP")), ("n", TypeSpec("LONG"))))
    value = to_nson({"when": "2027-01-01T00:00:00Z", "n": 3, "extra": "kept"}, spec)
    assert value == {"when": datetime(2027, 1, 1, tzinfo=UTC), "n": Long(3), "extra": "kept"}


def test_a_whole_row_is_read_back_column_by_column() -> None:
    types = {"blob": TypeSpec("BINARY"), "n": TypeSpec("LONG")}
    row = row_to_nson({"id": 1, "blob": base64.b64encode(b"hi").decode(), "n": 2}, types)
    assert row == {"id": 1, "blob": b"hi", "n": Long(2)}
