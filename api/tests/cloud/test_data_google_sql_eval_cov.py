"""The SQL evaluator's values and expressions, with no database: each JSON value kind is read as its
kind, a value that is not what it claims is refused, CAST to STRING reads each kind, a family column
is read from a table and a view column from a view, and a parameter that has no value is refused."""

import base64
from collections.abc import Callable

import pytest

from app.cloud.call import Refused
from app.cloud.data import google_sql_eval as ev

ROW = ev.CellRow(b"r1", {})
VIEW = ev.NamedRow({"x": (ev.INT64, 1)})
TRUE = ("lit", "BOOL", True)
NOT_A_BOOL = ("lit", "INT64", 1)


def refused_code(call: Callable[[], object]) -> str:
    with pytest.raises(Refused) as caught:
        call()
    return caught.value.code


def test_a_bool_a_raw_timestamp_and_a_bytes_value_are_read_as_their_kinds() -> None:
    assert ev.value_from_json({"boolValue": True}) == (ev.BOOL, True)
    assert ev.value_from_json({"rawTimestampMicros": 7}) == (ev.TIMESTAMP, 7)
    assert ev.value_from_json({"bytesValue": base64.b64encode(b"ab").decode()}) == (
        ev.BYTES,
        b"ab",
    )


def test_a_timestamp_with_an_offset_is_read_as_micros_since_the_epoch() -> None:
    assert ev.value_from_json({"timestampValue": "1970-01-01T00:00:01Z"}) == (ev.TIMESTAMP, 10**6)
    assert ev.value_from_json({"timestampValue": "1970-01-01T01:00:00+01:00"}) == (ev.TIMESTAMP, 0)


def test_a_timestamp_without_an_offset_is_refused_as_not_rfc3339() -> None:
    assert refused_code(lambda: ev.value_from_json({"timestampValue": "1970-01-01T00:00:01"})) == (
        "INVALID_ARGUMENT"
    )


def test_a_timestamp_that_is_not_a_time_is_refused() -> None:
    assert refused_code(lambda: ev.value_from_json({"timestampValue": "yesterday"})) == (
        "INVALID_ARGUMENT"
    )


def test_a_bytes_value_that_is_not_base64_is_refused() -> None:
    assert refused_code(lambda: ev.value_from_json({"rawValue": "!!!"})) == "INVALID_ARGUMENT"


def test_a_declared_type_that_is_not_an_object_is_not_built() -> None:
    assert refused_code(lambda: ev.kind_of_type("bytes")) == "UNIMPLEMENTED"


def test_a_condition_that_is_not_boolean_is_refused() -> None:
    assert refused_code(lambda: ev.keeps(NOT_A_BOOL, ROW, ev.Env())) == "INVALID_ARGUMENT"


def test_cast_to_string_reads_each_kind_and_keeps_null() -> None:
    env = ev.Env()
    assert ev.evaluate(("cast", ("lit", "INT64", -4), "STRING"), ROW, env) == (ev.STRING, "-4")
    assert ev.evaluate(("cast", TRUE, "STRING"), ROW, env) == (ev.STRING, "true")
    assert ev.evaluate(("cast", ("lit", "BOOL", False), "STRING"), ROW, env) == (ev.STRING, "false")
    assert ev.evaluate(("cast", ("lit", "BYTES", b"hi"), "STRING"), ROW, env) == (ev.STRING, "hi")
    assert ev.evaluate(("cast", ("lit", "STRING", "s"), "STRING"), ROW, env) == (ev.STRING, "s")
    assert ev.evaluate(("cast", ("lit", "NULL", None), "STRING"), ROW, env) == ev.NULL_VALUE


def test_cast_of_bytes_that_are_not_utf8_is_refused() -> None:
    cast = ("cast", ("lit", "BYTES", b"\xff"), "STRING")
    assert refused_code(lambda: ev.evaluate(cast, ROW, ev.Env())) == "INVALID_ARGUMENT"


def test_cast_of_a_timestamp_to_string_is_not_built() -> None:
    cast = ("cast", ("lit", "TIMESTAMP", 1), "STRING")
    assert refused_code(lambda: ev.evaluate(cast, ROW, ev.Env())) == "UNIMPLEMENTED"


def test_a_family_column_is_read_from_a_table_and_refused_on_a_view() -> None:
    assert ev.evaluate(("cell", "cf", b"q"), ROW, ev.Env()) == ev.NULL_VALUE
    cell = ev.CellRow(b"r1", {("cf", b"q"): (ev.BYTES, b"v")})
    assert ev.evaluate(("cell", "cf", b"q"), cell, ev.Env()) == (ev.BYTES, b"v")
    # An aggregate family's cell is read with its own kind, as the cell row gives it.
    total = ev.CellRow(b"r1", {("sum", b"q"): (ev.INT64, 12)})
    assert ev.evaluate(("cell", "sum", b"q"), total, ev.Env()) == (ev.INT64, 12)
    assert refused_code(lambda: ev.evaluate(("cell", "cf", b"q"), VIEW, ev.Env())) == (
        "INVALID_ARGUMENT"
    )


def test_a_plain_name_is_a_view_column_and_is_refused_on_a_table() -> None:
    assert ev.evaluate(("ident", "x"), VIEW, ev.Env()) == (ev.INT64, 1)
    assert refused_code(lambda: ev.evaluate(("ident", "x"), ROW, ev.Env())) == "INVALID_ARGUMENT"
    assert refused_code(lambda: ev.evaluate(("ident", "y"), VIEW, ev.Env())) == "INVALID_ARGUMENT"


def test_the_key_is_not_a_column_of_a_view() -> None:
    assert ev.evaluate(("key",), ROW, ev.Env()) == (ev.BYTES, b"r1")
    assert refused_code(lambda: ev.evaluate(("key",), VIEW, ev.Env())) == "INVALID_ARGUMENT"


def test_a_parameter_is_read_when_bound_and_refused_when_not() -> None:
    env = ev.Env(kinds={"p": ev.INT64}, values={"p": (ev.INT64, 3)})
    assert ev.evaluate(("param", "p"), ROW, env) == (ev.INT64, 3)
    assert refused_code(lambda: ev.evaluate(("param", "p"), ROW, ev.Env())) == "INVALID_ARGUMENT"


def test_is_null_and_is_not_null_read_the_value_kind() -> None:
    null = ("lit", "NULL", None)
    assert ev.evaluate(("isnull", null, False), ROW, ev.Env()) == (ev.BOOL, True)
    assert ev.evaluate(("isnull", null, True), ROW, ev.Env()) == (ev.BOOL, False)
    assert ev.evaluate(("isnull", TRUE, False), ROW, ev.Env()) == (ev.BOOL, False)


def test_not_negates_a_boolean_and_keeps_null() -> None:
    assert ev.evaluate(("not", TRUE), ROW, ev.Env()) == (ev.BOOL, False)
    assert ev.evaluate(("not", ("lit", "NULL", None)), ROW, ev.Env()) == ev.NULL_VALUE


def test_or_of_two_false_values_is_false() -> None:
    false = ("lit", "BOOL", False)
    assert ev.evaluate(("or", false, false), ROW, ev.Env()) == (ev.BOOL, False)


def test_a_static_kind_is_known_before_any_row() -> None:
    env = ev.Env(kinds={"p": ev.STRING})
    assert ev.static_kind(("lit", "INT64", 1), env, None) == ev.INT64
    assert ev.static_kind(("lit", "NULL", None), env, None) == ev.BYTES
    assert ev.static_kind(("param", "p"), env, None) == ev.STRING
    assert ev.static_kind(("param", "unknown"), env, None) == ev.BYTES
    assert ev.static_kind(("key",), env, None) == ev.BYTES
    assert ev.static_kind(("cell", "cf", b"q"), env, None) == ev.BYTES
    assert ev.static_kind(("cell", "sum", b"q"), env, None, frozenset({"sum"})) == ev.INT64
    assert ev.static_kind(("cast", TRUE, "STRING"), env, None) == ev.STRING
    assert ev.static_kind(("isnull", TRUE, False), env, None) == ev.BOOL
    assert ev.static_kind(("ident", "x"), env, {"x": ev.INT64}) == ev.INT64


def test_a_static_kind_of_a_name_needs_a_view_that_has_it() -> None:
    env = ev.Env()
    assert refused_code(lambda: ev.static_kind(("ident", "x"), env, None)) == "INVALID_ARGUMENT"
    assert refused_code(lambda: ev.static_kind(("ident", "y"), env, {"x": ev.INT64})) == (
        "INVALID_ARGUMENT"
    )


def test_two_values_of_one_kind_compare_as_their_kind() -> None:
    less = ("cmp", "<", ("lit", "INT64", 1), ("lit", "INT64", 2))
    assert ev.evaluate(less, ROW, ev.Env()) == (ev.BOOL, True)
    same = ("cmp", "=", ("lit", "STRING", "a"), ("lit", "STRING", "a"))
    assert ev.evaluate(same, ROW, ev.Env()) == (ev.BOOL, True)


def test_and_of_two_true_values_is_true() -> None:
    both = ("and", TRUE, TRUE)
    assert ev.evaluate(both, ROW, ev.Env()) == (ev.BOOL, True)


def test_an_expression_this_server_does_not_evaluate_is_not_built() -> None:
    assert refused_code(lambda: ev.evaluate(("bogus",), ROW, ev.Env())) == "UNIMPLEMENTED"
