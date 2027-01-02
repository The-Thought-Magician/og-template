"""The pure parts of Bigtable's SQL and aggregates, with no database: the CRC32C check value, the
varints of the proto form, the parser's tree and its refusals, SQL's three-valued logic, the kinds
of
parameters, and the rules of the Sum, Max and Min aggregates."""

import base64

import pytest

from app.cloud.call import Refused
from app.cloud.data import google_bt_agg as agg
from app.cloud.data import google_sql_eval as ev
from app.cloud.data import google_sql_wire as wire
from app.cloud.data.google_sql_parse import parse, tokenize


def test_crc32c_matches_the_standard_check_value() -> None:
    assert wire.crc32c(b"123456789") == 0xE3069283
    assert wire.crc32c(b"") == 0


def test_varints_of_the_proto_form() -> None:
    assert wire._varint(300) == b"\xac\x02"  # noqa: SLF001
    assert len(wire._varint(-1)) == 10  # noqa: SLF001


def test_a_parsed_select_has_its_columns_source_and_filter() -> None:
    query = parse("SELECT _key, cf['q'] AS v FROM t1 WHERE cf['q'] = 'x' LIMIT 3")
    assert query.source == "t1"
    assert query.items[0].expr == ("key",)
    assert query.items[1].expr == ("cell", "cf", b"q")
    assert query.items[1].alias == "v"
    assert query.where == ("cmp", "=", ("cell", "cf", b"q"), ("lit", "STRING", "x"))
    assert query.limit == ("lit", "INT64", 3)


def test_string_escapes_and_bytes_literals() -> None:
    tokens = tokenize(r"SELECT _key FROM t WHERE _key = 'a\'b' AND _key = b'\x41'")
    values = [t.value for t in tokens if t.kind in ("str", "bytes")]
    assert values == ["a'b", b"A"]


def test_a_timestamp_constructor_is_a_micros_literal() -> None:
    query = parse("SELECT _key FROM t(as_of => TIMESTAMP_FROM_UNIX_MILLIS(2))")
    assert query.as_of == ("lit", "TIMESTAMP", 2000)


@pytest.mark.parametrize(
    "text",
    [
        "SELECT _key FROM t ORDER BY _key",
        "SELECT _key FROM t(before => TIMESTAMP('2020-01-01T00:00:00Z'))",
        "SELECT ABS(_key) FROM t",
        "SELECT _key FROM t WHERE _key = 1.5",
        "SELECT * FROM t",
    ],
)
def test_refused_text_is_a_refusal_with_a_sentence(text: str) -> None:
    with pytest.raises(Refused) as caught:
        parse(text)
    assert caught.value.code in ("UNIMPLEMENTED", "INVALID_ARGUMENT")
    assert caught.value.message


def test_a_query_over_the_byte_limit_is_refused() -> None:
    with pytest.raises(Refused) as caught:
        parse("SELECT _key FROM t WHERE _key = '" + "x" * 10_001 + "'")
    assert caught.value.code == "INVALID_ARGUMENT"


def test_null_compares_to_null_and_a_null_condition_drops_the_row() -> None:
    env = ev.Env()
    row = ev.CellRow(b"r1", {})
    missing = ev.evaluate(("cell", "cf", b"q"), row, env)
    assert missing == ev.NULL_VALUE
    assert (
        ev.evaluate(("cmp", "=", ("cell", "cf", b"q"), ("lit", "BYTES", b"x")), row, env)
        == ev.NULL_VALUE
    )
    assert ev.keeps(("cmp", "=", ("cell", "cf", b"q"), ("lit", "BYTES", b"x")), row, env) is False


def test_and_or_not_follow_three_valued_logic() -> None:
    env = ev.Env()
    row = ev.CellRow(b"r1", {})
    null = ("cmp", "=", ("cell", "cf", b"q"), ("lit", "BYTES", b"x"))
    true = ("lit", "BOOL", True)
    false = ("lit", "BOOL", False)
    assert ev.evaluate(("and", null, false), row, env) == (ev.BOOL, False)
    assert ev.evaluate(("or", null, true), row, env) == (ev.BOOL, True)
    assert ev.evaluate(("or", null, false), row, env) == ev.NULL_VALUE
    assert ev.evaluate(("not", null), row, env) == ev.NULL_VALUE


def test_a_string_and_bytes_compare_as_bytes() -> None:
    env = ev.Env()
    row = ev.CellRow(b"r1", {})
    assert ev.evaluate(("cmp", "=", ("key",), ("lit", "STRING", "r1")), row, env) == (ev.BOOL, True)


def test_an_int_and_a_string_do_not_compare() -> None:
    with pytest.raises(Refused) as caught:
        ev.evaluate(
            ("cmp", "=", ("lit", "INT64", 1), ("lit", "TIMESTAMP", 1)), ev.CellRow(b"r"), ev.Env()
        )
    assert caught.value.code == "INVALID_ARGUMENT"


def test_value_json_kinds_and_a_range_check() -> None:
    assert ev.value_from_json({"rawValue": base64.b64encode(b"ab").decode()}) == (ev.BYTES, b"ab")
    assert ev.value_from_json({"stringValue": "x"}) == (ev.STRING, "x")
    assert ev.value_from_json({"intValue": "-3"}) == (ev.INT64, -3)
    assert ev.value_from_json({}) == ev.NULL_VALUE
    with pytest.raises(Refused):
        ev.value_from_json({"intValue": str(2**63)})
    with pytest.raises(Refused):
        ev.value_from_json({"dateValue": {}})


def test_declared_types_name_their_kinds() -> None:
    assert ev.kind_of_type({"bytesType": {}}) == ev.BYTES
    assert ev.kind_of_type({"int64Type": {}}) == ev.INT64
    with pytest.raises(Refused):
        ev.kind_of_type({"floatType": {}})


def test_a_sum_takes_the_old_state_and_the_input() -> None:
    first = agg.combine("sum", None, 5)
    assert int.from_bytes(agg.combine("sum", first, 7), "big", signed=True) == 12


def test_max_and_min_keep_the_right_end() -> None:
    state = agg.combine("max", None, 4)
    assert int.from_bytes(agg.combine("max", state, 9), "big", signed=True) == 9
    state = agg.combine("min", None, -2)
    assert int.from_bytes(agg.combine("min", state, 3), "big", signed=True) == -2


def test_a_family_value_type_is_kept_in_full_form() -> None:
    value_type = agg.check_value_type(
        {
            "aggregateType": {
                "inputType": {"int64Type": {"encoding": {"bigEndianBytes": {}}}},
                "sum": {},
            }
        }
    )
    assert value_type["aggregateType"]["stateType"] == {
        "int64Type": {"encoding": {"bigEndianBytes": {}}}
    }
    assert agg.aggregate_kind({"valueType": value_type}) == "sum"
    assert agg.aggregate_kind({}) is None


def test_an_aggregate_with_no_inputs_type_is_invalid() -> None:
    with pytest.raises(Refused) as caught:
        agg.check_value_type({"aggregateType": {"sum": {}}})
    assert caught.value.code == "INVALID_ARGUMENT"
