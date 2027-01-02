"""Unit tests of the pipeline expressions and aggregates: no database, no HTTP. The pipelines on
real
rows are in test_data_google_pipeline.py."""

import pytest

from app.cloud.call import Refused
from app.cloud.data import google_pipeline_agg as agg
from app.cloud.data import google_pipeline_fn as fx

NAME = "projects/p/databases/(default)/documents/users/u1"
FIELDS = {
    "a": {"mapValue": {"fields": {"b": {"integerValue": "4"}}}},
    "s": {"stringValue": "héllo"},
    "xs": {"arrayValue": {"values": [{"integerValue": "1"}, {"stringValue": "x"}]}},
}


def num(value: int) -> dict:
    return {"integerValue": str(value)}


def call(name: str, *args: dict) -> dict:
    return {"functionValue": {"name": name, "args": list(args)}}


def ev(expr: dict, fields: dict | None = None) -> dict | None:
    return fx.evaluate(expr, FIELDS if fields is None else fields, NAME)


def refused(expr: dict) -> str:
    with pytest.raises(Refused) as caught:
        ev(expr)
    return caught.value.code


def test_constants_and_field_paths_are_read() -> None:
    assert ev(num(3)) == num(3)
    assert ev({"fieldReferenceValue": "a.b"}) == num(4)
    assert ev({"fieldReferenceValue": "missing"}) is None
    assert ev({"fieldReferenceValue": "__name__"}) == {"referenceValue": NAME}
    assert ev(call("document_id")) == {"stringValue": "u1"}
    assert ev(call("collection_id")) == {"stringValue": "users"}


def test_map_and_array_expressions_drop_absent_items() -> None:
    out = ev({"mapValue": {"fields": {"x": num(1), "y": {"fieldReferenceValue": "nope"}}}})
    assert out == {"mapValue": {"fields": {"x": num(1)}}}
    arr = ev({"arrayValue": {"values": [num(1), {"fieldReferenceValue": "nope"}]}})
    assert arr == {"arrayValue": {"values": [num(1)]}}


def test_integer_arithmetic_stays_exact_and_overflows_to_double() -> None:
    big = 2**53 + 1
    assert ev(call("add", num(big), num(1))) == num(big + 1)
    assert ev(call("multiply", num(2**62), num(2))) == {"doubleValue": float(2**63)}
    assert ev(call("subtract", num(5), num(7))) == num(-2)


def test_division_modulo_and_power() -> None:
    assert ev(call("divide", num(7), num(2))) == {"doubleValue": 3.5}
    assert ev(call("divide", num(7), num(0))) is None
    assert ev(call("mod", num(7), num(3))) == {"doubleValue": 1.0}
    assert ev(call("pow", num(2), num(10))) == {"doubleValue": 1024.0}
    assert ev(call("sqrt", num(-1))) is None
    assert ev(call("add", num(1), {"stringValue": "1"})) is None


def test_equality_and_order_across_number_kinds() -> None:
    assert ev(call("equal", num(1), {"doubleValue": 1.0})) == {"booleanValue": True}
    assert ev(call("equal", num(1), {"stringValue": "1"})) == {"booleanValue": False}
    assert ev(call("equal", num(1), {"fieldReferenceValue": "nope"})) is None
    assert ev(call("less_than", num(1), {"stringValue": "1"})) is None
    assert ev(call("cmp", num(1), num(2))) == num(-1)
    assert ev(call("not_equal_any", num(1), {"arrayValue": {"values": [num(1)]}})) == {
        "booleanValue": False
    }


def test_logic_uses_three_values() -> None:
    true, false = {"booleanValue": True}, {"booleanValue": False}
    assert ev(call("and", true, false)) == false
    assert ev(call("or", false, true)) == true
    assert ev(call("and", true, {"fieldReferenceValue": "nope"})) is None
    assert ev(call("not", true)) == false
    assert ev(call("xor", true, true)) == false
    assert ev(call("conditional", false, num(1), num(2))) == num(2)
    assert ev(call("coalesce", {"fieldReferenceValue": "nope"}, num(5))) == num(5)
    assert ev(call("if_absent", {"fieldReferenceValue": "nope"}, num(6))) == num(6)


def test_strings_and_patterns() -> None:
    assert ev(call("string_concat", {"stringValue": "a"}, {"stringValue": "b"})) == {
        "stringValue": "ab"
    }
    assert ev(call("to_upper", {"stringValue": "ab"})) == {"stringValue": "AB"}
    assert ev(call("char_length", {"fieldReferenceValue": "s"})) == num(5)
    assert ev(call("byte_length", {"fieldReferenceValue": "s"})) == num(6)
    assert ev(call("substring", {"fieldReferenceValue": "s"}, num(1), num(3))) == {
        "stringValue": "éll"
    }
    assert ev(call("like", {"stringValue": "abc"}, {"stringValue": "a%_"})) == {
        "booleanValue": True
    }
    assert ev(call("regex_match", {"stringValue": "abc"}, {"stringValue": "a.c"})) == {
        "booleanValue": True
    }
    assert ev(call("regex_contains", {"stringValue": "abc"}, {"stringValue": "b"})) == {
        "booleanValue": True
    }
    assert ev(
        call(
            "string_replace_all", {"stringValue": "aa"}, {"stringValue": "a"}, {"stringValue": "b"}
        )
    ) == {"stringValue": "bb"}


def test_bad_and_long_patterns_are_refused() -> None:
    bad = call("regex_match", {"stringValue": "x"}, {"stringValue": "("})
    assert refused(bad) == "INVALID_ARGUMENT"
    long = call("regex_match", {"stringValue": "x"}, {"stringValue": "a" * 1001})
    assert refused(long) == "INVALID_ARGUMENT"


def test_arrays_maps_types_and_timestamps() -> None:
    arr = {"fieldReferenceValue": "xs"}
    assert ev(call("array_contains", arr, {"stringValue": "x"})) == {"booleanValue": True}
    assert ev(call("array_length", arr)) == num(2)
    assert ev(call("array_get", arr, num(5))) is None
    assert ev(call("map_get", {"fieldReferenceValue": "a"}, {"stringValue": "b"})) == num(4)
    assert ev(call("map_keys", {"fieldReferenceValue": "a"})) == {
        "arrayValue": {"values": [{"stringValue": "b"}]}
    }
    assert ev(call("type", num(1))) == {"stringValue": "int64"}
    assert ev(call("is_type", {"stringValue": "x"}, {"stringValue": "string"})) == {
        "booleanValue": True
    }
    moment = {"timestampValue": "2026-01-01T00:00:00Z"}
    later = ev(call("timestamp_add", moment, {"stringValue": "minute"}, num(90)))
    assert later == {"timestampValue": "2026-01-01T01:30:00.000000Z"}
    assert ev(call("unix_seconds_to_timestamp", num(0))) == {
        "timestampValue": "1970-01-01T00:00:00.000000Z"
    }


def test_refused_and_unknown_functions() -> None:
    assert refused(call("geo_distance", num(1))) == "UNIMPLEMENTED"
    assert refused(call("cosine_distance", num(1))) == "INVALID_ARGUMENT"
    assert refused(call("nosuch_function")) == "UNIMPLEMENTED"
    assert refused({"variableReferenceValue": "v"}) == "INVALID_ARGUMENT"
    assert refused({"pipelineValue": {}}) == "UNIMPLEMENTED"


def test_nesting_and_argument_counts_are_limited() -> None:
    deep: dict = num(1)
    for _ in range(25):
        deep = call("add", deep, num(0))
    assert refused(deep) == "INVALID_ARGUMENT"
    many = call("add", *[num(1)] * 51)
    assert refused(many) == "INVALID_ARGUMENT"


def test_truthy_is_true_only_for_true() -> None:
    assert fx.truthy({"booleanValue": True}) is True
    assert fx.truthy({"booleanValue": False}) is False
    assert fx.truthy(None) is False
    assert fx.truthy(num(1)) is False


def test_aggregates_skip_absent_values() -> None:
    values = [num(1), None, num(2)]
    assert agg.apply_aggregate("count", values, 3) == num(2)
    assert agg.apply_aggregate("count", [], 3) == num(3)
    assert agg.apply_aggregate("count_if", [{"booleanValue": True}, None], 2) == num(1)
    assert agg.apply_aggregate("sum", values, 3) == num(3)
    assert agg.apply_aggregate("sum", [{"doubleValue": 0.5}, num(1)], 2) == {"doubleValue": 1.5}
    assert agg.apply_aggregate("sum", [{"stringValue": "x"}], 1) is None
    assert agg.apply_aggregate("average", values, 3) == {"doubleValue": 1.5}
    assert agg.apply_aggregate("average", [], 0) is None
    assert agg.apply_aggregate("minimum", values, 3) == num(1)
    assert agg.apply_aggregate("maximum", values, 3) == num(2)
    assert agg.apply_aggregate("minimum", [None], 1) is None
    assert agg.apply_aggregate("count_distinct", [num(1), num(1), num(2)], 3) == num(2)
    assert agg.apply_aggregate("array_agg", [num(1)], 1) == {"arrayValue": {"values": [num(1)]}}
    assert agg.apply_aggregate("array_agg_distinct", [num(1), num(1)], 2) == {
        "arrayValue": {"values": [num(1)]}
    }
    assert agg.apply_aggregate("first", values, 3) == num(1)
    assert agg.apply_aggregate("last", values, 3) == num(2)
    assert agg.apply_aggregate("first", [], 0) is None
    with pytest.raises(Refused) as caught:
        agg.apply_aggregate("median", values, 3)
    assert caught.value.code == "UNIMPLEMENTED"
