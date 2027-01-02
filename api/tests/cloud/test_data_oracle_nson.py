"""NSON, the binary values of the Borneo client: the bytes of known values, every type read back as
it was written, and each kind of damaged message refused with a sentence. No database is needed."""

from datetime import UTC, datetime
from decimal import Decimal

import pytest

from app.cloud.data import oracle_nson as nson
from app.cloud.data.oracle_nson import EMPTY, JSON_NULL, Long, NsonError


def test_known_values_have_the_client_bytes() -> None:
    assert nson.encode(None) == bytes([11])
    assert nson.encode(True) == bytes([2, 1])
    assert nson.encode(5) == bytes([4, 132])
    assert nson.encode("ab") == bytes([7, 129, 97, 98])
    assert nson.encode(Long(5)) == bytes([5, 132])
    assert nson.encode(JSON_NULL) == bytes([10])
    assert nson.encode(EMPTY) == bytes([12])


@pytest.mark.parametrize(
    "number",
    [0, 1, -1, 119, 120, 121, -119, -120, 300, -300, 70000, -70000, 2**31 - 1, -(2**31)],
)
def test_integers_round_trip(number: int) -> None:
    assert nson.decode(nson.encode(number)) == number


@pytest.mark.parametrize("number", [2**31, -(2**31) - 1, 2**40, -(2**60), 2**63 - 1, -(2**63)])
def test_longs_round_trip(number: int) -> None:
    assert nson.decode(nson.encode(number)) == number


def test_a_long_is_written_as_a_long_even_when_small() -> None:
    assert nson.encode(Long(5))[0] == nson.T_LONG
    assert nson.decode(nson.encode(Long(5))) == 5


def test_a_number_too_big_for_a_long_is_refused() -> None:
    with pytest.raises(NsonError, match="too big"):
        nson.encode(2**64)


def test_sorted_integers_keep_their_order_as_bytes() -> None:
    numbers = [-(2**31), -70000, -300, -120, -1, 0, 1, 120, 121, 300, 70000, 2**31 - 1]
    encoded = [nson._sorted(number, 4) for number in numbers]
    assert encoded == sorted(encoded)


def test_doubles_booleans_and_text_round_trip() -> None:
    for value in (0.5, -2.25, True, False, "", "héllo ✓", b"\x00\x01\xff", bytearray(b"ab")):
        decoded = nson.decode(nson.encode(value))
        assert decoded == (bytes(value) if isinstance(value, bytearray) else value)


def test_timestamps_are_utc_text_and_read_back_as_dates() -> None:
    moment = datetime(2027, 1, 1, 12, 30, 5, 250000, tzinfo=UTC)
    assert nson.encode(moment)[0] == nson.T_TIMESTAMP
    assert nson.decode(nson.encode(moment)) == moment


def test_a_timestamp_with_no_zone_is_read_as_utc() -> None:
    writer = nson.Writer()
    writer.out.append(nson.T_TIMESTAMP)
    writer.text("2027-01-01T00:00:00")
    assert nson.decode(bytes(writer.out)) == datetime(2027, 1, 1, tzinfo=UTC)


def test_a_timestamp_that_is_not_a_date_is_refused() -> None:
    writer = nson.Writer()
    writer.out.append(nson.T_TIMESTAMP)
    writer.text("yesterday")
    with pytest.raises(NsonError, match="not a date"):
        nson.decode(bytes(writer.out))


def test_decimals_round_trip_as_text() -> None:
    assert nson.decode(nson.encode(Decimal("12.50"))) == Decimal("12.50")


def test_maps_and_lists_nest_and_keep_their_order() -> None:
    value = {"b": [1, "two", {"three": None}], "a": {"x": True, "y": [[]]}, "e": {}}
    assert nson.decode(nson.encode(value)) == value


def test_a_map_has_the_byte_count_and_count_in_front() -> None:
    data = nson.encode({"k": 1})
    assert data[0] == nson.T_MAP
    assert int.from_bytes(data[1:5], "big", signed=True) == len(data) - 5
    assert int.from_bytes(data[5:9], "big", signed=True) == 1


def test_a_map_with_a_repeated_name_keeps_the_later_value() -> None:
    # The Borneo client writes its consistency name twice in one query, and the cloud reads it.
    body = nson.Writer()
    body.text("k")
    body.value(1)
    body.text("k")
    body.value(2)
    writer = nson.Writer()
    writer.out.append(nson.T_MAP)
    writer.full_int(len(body.result()) + 4)
    writer.full_int(2)
    writer.out += body.result()
    assert nson.decode(bytes(writer.out)) == {"k": 2}


def test_a_truncated_message_is_refused_not_read_past() -> None:
    data = nson.encode({"name": "value", "n": [1, 2, 3]})
    for cut in range(1, len(data)):
        with pytest.raises(NsonError):
            nson.decode(data[:cut])


def test_trailing_bytes_are_refused() -> None:
    with pytest.raises(NsonError, match="after its end"):
        nson.decode(nson.encode(1) + b"\x00")


def test_an_unknown_type_code_is_refused() -> None:
    with pytest.raises(NsonError, match="not known"):
        nson.decode(bytes([99]))


def test_a_map_whose_length_is_wrong_is_refused() -> None:
    data = bytearray(nson.encode({"k": 1}))
    data[4] += 1
    with pytest.raises(NsonError):
        nson.decode(bytes(data))


def test_a_number_longer_than_its_type_is_refused() -> None:
    # 0xFC says five more bytes follow, and an INTEGER has room for four.
    with pytest.raises(NsonError, match="longer than its type"):
        nson.decode(bytes([nson.T_INTEGER, 0xFC, 1, 2, 3, 4, 5]))


def test_a_negative_text_length_other_than_none_is_refused() -> None:
    # 125 is the sorted form of -2, which is no length at all.
    with pytest.raises(NsonError, match="negative length"):
        nson.decode(bytes([nson.T_STRING, 125]))


def test_text_that_is_not_utf8_is_refused() -> None:
    # 129 is the sorted form of a length of 2.
    with pytest.raises(NsonError, match="not UTF-8"):
        nson.decode(bytes([nson.T_STRING, 129, 0xFF, 0xFE]))


def test_a_number_that_is_not_a_number_is_refused() -> None:
    writer = nson.Writer()
    writer.out.append(nson.T_NUMBER)
    writer.text("twelve")
    with pytest.raises(NsonError, match="not a number"):
        nson.decode(bytes(writer.out))


def test_nesting_past_the_limit_is_refused() -> None:
    value: object = 1
    for _ in range(nson.MAX_DEPTH + 2):
        value = [value]
    with pytest.raises(NsonError, match="nests deeper"):
        nson.encode(value)


def test_a_value_with_no_nson_type_is_refused() -> None:
    with pytest.raises(NsonError, match="no NSON type"):
        nson.encode(object())


def test_a_non_text_map_key_is_refused_on_the_way_out() -> None:
    with pytest.raises(NsonError, match="not text"):
        nson.encode({1: "x"})


def test_a_list_count_over_the_item_limit_is_refused() -> None:
    writer = nson.Writer()
    writer.out.append(nson.T_ARRAY)
    writer.full_int(4)
    writer.full_int(nson.MAX_ITEMS + 1)
    with pytest.raises(NsonError, match="bad size"):
        nson.decode(bytes(writer.out))


def test_a_null_text_and_a_null_blob_read_back_as_none() -> None:
    writer = nson.Writer()
    writer.out.append(nson.T_STRING)
    writer.text(None)
    writer.out.append(nson.T_BINARY)
    writer.blob(None)
    reader = nson.Reader(bytes(writer.out))
    assert reader.value() is None
    assert reader.value() is None
