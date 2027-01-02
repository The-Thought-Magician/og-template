"""The pipeline's string, array, map, type and timestamp functions, checked without a database: each
gives its answer for its arguments, gives no answer (absent) when an argument is absent or of the
wrong kind, refuses a regular expression that is too long or not valid, and gives no answer where a
timestamp would leave the range of time."""

import base64

import pytest

from app.cloud.call import Refused
from app.cloud.data import google_pipeline_fn as fx

from .test_data_google_pipeline_units import NAME, call, num

ABSENT = {"fieldReferenceValue": "missing"}
TRUE = {"booleanValue": True}
FALSE = {"booleanValue": False}


def text(value: str) -> dict:
    return {"stringValue": value}


def arr(*values: dict) -> dict:
    return {"arrayValue": {"values": list(values)}}


def mapped(**fields: dict) -> dict:
    return {"mapValue": {"fields": fields}}


def ts(value: str) -> dict:
    return {"timestampValue": value}


def ev(expr: dict) -> dict | None:
    return fx.evaluate(expr, {}, NAME)


def micros(expr: dict) -> dict | None:
    return ev(call("timestamp_to_unix_micros", expr))


def refused_code(expr: dict) -> str:
    with pytest.raises(Refused) as caught:
        ev(expr)
    return caught.value.code


def test_string_functions_give_the_text_they_name() -> None:
    assert ev(call("string_concat", text("a"), text("b"))) == text("ab")
    assert ev(call("to_upper", text("ab"))) == text("AB")
    assert ev(call("to_lower", text("AB"))) == text("ab")
    assert ev(call("trim", text("  a "))) == text("a")
    assert ev(call("ltrim", text("  a "))) == text("a ")
    assert ev(call("rtrim", text("  a "))) == text("  a")
    assert ev(call("string_reverse", text("abc"))) == text("cba")


def test_a_string_function_with_an_absent_text_is_absent() -> None:
    assert ev(call("concat", text("a"), ABSENT)) is None
    assert ev(call("to_upper", ABSENT)) is None
    assert ev(call("char_length", ABSENT)) is None
    assert ev(call("byte_length", ABSENT)) is None


def test_lengths_count_characters_in_text_and_bytes_in_bytes() -> None:
    assert ev(call("char_length", text("héllo"))) == num(5)
    assert ev(call("byte_length", text("héllo"))) == num(6)
    assert ev(call("byte_length", {"bytesValue": base64.b64encode(b"abc").decode()})) == num(3)
    assert ev(call("char_length", num(1))) is None


def test_a_text_test_reads_a_literal_pattern_and_the_pattern_is_not_a_regex() -> None:
    assert ev(call("starts_with", text("abc"), text("ab"))) == TRUE
    assert ev(call("ends_with", text("abc"), text("bc"))) == TRUE
    assert ev(call("string_contains", text("abc"), text("d"))) == FALSE
    assert ev(call("like", text("abc"), text("a%"))) == TRUE
    assert ev(call("like", text("abc"), text("a_c"))) == TRUE
    assert ev(call("like", text("abc"), text("a.c"))) == FALSE
    assert ev(call("starts_with", ABSENT, text("a"))) is None


def test_a_regex_matches_the_whole_text_or_a_part_of_it() -> None:
    assert ev(call("regex_match", text("abc"), text("a.c"))) == TRUE
    assert ev(call("regex_match", text("abc"), text("b"))) == FALSE
    assert ev(call("regex_contains", text("xabcx"), text("b"))) == TRUE


def test_a_regex_that_is_too_long_or_not_valid_is_refused() -> None:
    assert refused_code(call("regex_match", text("a"), text("a" * 1001))) == "INVALID_ARGUMENT"
    assert refused_code(call("regex_contains", text("a"), text("a" * 1001))) == "INVALID_ARGUMENT"
    assert refused_code(call("regex_match", text("a"), text("("))) == "INVALID_ARGUMENT"
    assert refused_code(call("regex_contains", text("a"), text("("))) == "INVALID_ARGUMENT"


def test_substring_takes_a_start_and_an_optional_length() -> None:
    assert ev(call("substring", text("hello"), num(1))) == text("ello")
    assert ev(call("substring", text("hello"), num(1), num(3))) == text("ell")
    assert ev(call("substring", ABSENT, num(1))) is None


def test_replace_changes_the_first_match_or_every_match() -> None:
    assert ev(call("string_replace_one", text("aaa"), text("a"), text("b"))) == text("baa")
    assert ev(call("string_replace_all", text("aaa"), text("a"), text("b"))) == text("bbb")
    assert ev(call("string_replace_all", ABSENT, text("a"), text("b"))) is None


def test_join_needs_an_array_of_texts_and_a_delimiter() -> None:
    assert ev(call("join", arr(text("a"), text("b")), text("-"))) == text("a-b")
    assert ev(call("join", arr(text("a"), num(1)), text("-"))) is None
    assert ev(call("join", ABSENT, text("-"))) is None
    assert ev(call("join", arr(text("a")), ABSENT)) is None


def test_array_membership_reads_each_value_and_needs_arrays() -> None:
    assert ev(call("array_contains", arr(num(1)), num(1))) == TRUE
    assert ev(call("array_contains", arr(num(1)), num(2))) == FALSE
    assert ev(call("array_contains", arr(num(1)), ABSENT)) is None
    assert ev(call("array_contains_any", arr(num(1), num(2)), arr(num(3), num(2)))) == TRUE
    assert ev(call("array_contains_any", arr(num(1)), ABSENT)) is None
    assert ev(call("array_contains_all", arr(num(1), num(2)), arr(num(2)))) == TRUE
    assert ev(call("array_contains_all", arr(num(1)), arr(num(3)))) == FALSE
    assert ev(call("array_contains_all", ABSENT, arr(num(3)))) is None


def test_array_length_concat_get_and_reverse() -> None:
    assert ev(call("array_length", arr(num(1), num(2)))) == num(2)
    assert ev(call("array_concat", arr(num(1)), arr(num(2), num(3)))) == arr(num(1), num(2), num(3))
    assert ev(call("array_concat", arr(num(1)), ABSENT)) is None
    assert ev(call("array_get", arr(num(5), num(6)), num(1))) == num(6)
    assert ev(call("array_get", arr(num(5)), num(3))) is None
    assert ev(call("array_get", arr(num(5)), num(-1))) is None
    assert ev(call("array_reverse", arr(num(1), num(2)))) == arr(num(2), num(1))
    assert ev(call("array_length", ABSENT)) is None


def test_map_get_keys_and_values_read_a_map_by_its_sorted_keys() -> None:
    assert ev(call("map_get", mapped(a=num(1)), text("a"))) == num(1)
    assert ev(call("map_get", mapped(a=num(1)), text("b"))) is None
    assert ev(call("map_get", num(1), text("a"))) is None
    assert ev(call("map_keys", mapped(b=num(2), a=num(1)))) == arr(text("a"), text("b"))
    assert ev(call("map_values", mapped(b=num(2), a=num(1)))) == arr(num(1), num(2))
    assert ev(call("map_keys", ABSENT)) is None
    assert ev(call("map_values", num(1))) is None


def test_type_gives_the_name_of_a_value_kind() -> None:
    assert ev(call("type", num(1))) == text("int64")
    assert ev(call("type", text("a"))) == text("string")
    assert ev(call("type", ABSENT)) is None
    assert ev(call("is_type", num(1), text("int64"))) == TRUE
    assert ev(call("is_type", num(1), text("string"))) == FALSE
    assert ev(call("is_type", num(1), ABSENT)) is None


def test_timestamp_add_and_subtract_move_by_the_unit_given() -> None:
    start = ts("1970-01-01T00:00:00Z")
    assert micros(call("timestamp_add", start, text("second"), num(2))) == num(2_000_000)
    assert micros(call("timestamp_subtract", start, text("minute"), num(1))) == num(-60_000_000)
    assert micros(call("timestamp_add", start, text("week"), num(1))) is None
    assert micros(call("timestamp_add", ABSENT, text("second"), num(1))) is None


def test_a_timestamp_reads_as_micros_and_numbers_read_as_timestamps() -> None:
    assert micros(ts("1970-01-01T00:00:01Z")) == num(1_000_000)
    assert micros(num(1)) is None
    assert micros(ABSENT) is None
    assert micros(call("unix_millis_to_timestamp", num(1500))) == num(1_500_000)
    assert micros(call("unix_seconds_to_timestamp", num(2))) == num(2_000_000)
    assert micros(call("unix_micros_to_timestamp", num(7))) == num(7)
    assert ev(call("unix_seconds_to_timestamp", ABSENT)) is None


def test_a_timestamp_beyond_the_range_of_time_is_absent_and_not_an_error() -> None:
    assert ev(call("timestamp_add", ts("1970-01-01T00:00:00Z"), text("day"), num(10**15))) is None
    assert ev(call("unix_seconds_to_timestamp", num(10**15))) is None


def test_a_map_read_with_an_absent_key_gives_no_answer() -> None:
    assert ev(call("map_get", mapped(a=num(1)), ABSENT)) is None
