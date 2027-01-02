"""DynamoDB's pure parts: values, expressions, their evaluation, the legacy forms and the key split.
No database and no server: each case builds its trees and items here."""

import base64
from collections.abc import Callable
from decimal import Decimal

import pytest

from app.cloud.call import Refused
from app.cloud.data import amazon_eval as ev
from app.cloud.data import amazon_expr as expr
from app.cloud.data import amazon_legacy as legacy
from app.cloud.data import amazon_read as read
from app.cloud.data import amazon_types as types
from app.cloud.data.tables_amazon import DynamoTable


def names(name_map: dict[str, str] | None = None, value_map: dict | None = None) -> expr.Names:
    return expr.Names(names=name_map or {}, values=value_map or {})


def refusal(work: Callable[[], object]) -> str:
    with pytest.raises(Refused) as caught:
        work()
    return caught.value.code


@pytest.mark.parametrize(
    "text", ["1", "-1.5", "0", "1e3", ".5", "12345678901234567890123456789012345678"]
)
def test_numbers_that_dynamodb_takes(text: str) -> None:
    assert types.decode_number(text) == Decimal(text)


@pytest.mark.parametrize("text", ["abc", "", "1e200", "1" * 39, "NaN", "inf"])
def test_numbers_that_dynamodb_refuses(text: str) -> None:
    assert refusal(lambda: types.decode_number(text)) == "ValidationException"


def test_numbers_compare_by_value_not_by_text() -> None:
    assert types.equal({"N": "1.0"}, {"N": "1"})
    assert types.compare({"N": "10"}, {"N": "9"}) == 1
    assert types.canonical_number(Decimal("1.50")) == "1.5"
    assert types.canonical_number(Decimal("0E+2")) == "0"


def test_sets_and_containers_compare_by_members() -> None:
    assert types.equal({"SS": ["a", "b"]}, {"SS": ["b", "a"]})
    assert types.equal({"M": {"x": {"N": "1"}}}, {"M": {"x": {"N": "1.0"}}})
    assert not types.equal({"L": [{"S": "a"}]}, {"L": [{"S": "b"}]})


@pytest.mark.parametrize(
    "good",
    [
        {"S": "x"},
        {"N": "1"},
        {"B": base64.b64encode(b"a").decode()},
        {"SS": ["a"]},
        {"NS": ["1"]},
        {"BS": [base64.b64encode(b"a").decode()]},
        {"M": {"a": {"NULL": True}}},
        {"L": [{"BOOL": True}]},
        {"NULL": True},
        {"BOOL": False},
    ],
)
def test_value_shapes_that_are_accepted(good: dict) -> None:
    assert types.check_value(good) == good


@pytest.mark.parametrize(
    "bad",
    [
        {},
        {"S": "a", "N": "1"},
        {"X": 1},
        {"NULL": False},
        {"BOOL": "yes"},
        {"SS": []},
        {"SS": ["a", "a"]},
        {"B": "!!"},
        {"S": 1},
        {"M": []},
        {"L": {}},
    ],
)
def test_value_shapes_that_are_refused(bad: dict) -> None:
    assert refusal(lambda: types.check_value(bad)) == "ValidationException"


def test_nesting_is_limited() -> None:
    value: dict = {"S": "x"}
    for _ in range(40):
        value = {"L": [value]}
    assert refusal(lambda: types.check_value(value)) == "ValidationException"


def test_item_size_counts_names_and_values() -> None:
    assert types.item_size({"a": {"S": "xx"}}) == 3
    assert types.key_text({"N": "1.0"}) == "1"


def test_sort_columns_hold_one_typed_value() -> None:
    assert types.typed_sort_columns({"S": "x"})["rk_s"] == "x"
    assert types.typed_sort_columns({"N": "2"})["rk_n"] == Decimal(2)
    assert types.typed_sort_columns(None) == {"rk_s": None, "rk_n": None, "rk_b": None}


def test_condition_is_parsed_and_evaluated() -> None:
    nm = names({"#a": "a"}, {":v": {"N": "5"}})
    node = expr.condition("#a > :v AND attribute_exists(b)", nm)
    assert ev.evaluate(node, {"a": {"N": "6"}, "b": {"S": "x"}}, nm)
    assert not ev.evaluate(node, {"a": {"N": "4"}, "b": {"S": "x"}}, nm)
    assert nm.used == {"#a", ":v"}


def test_functions_and_operators_in_conditions() -> None:
    nm = names(
        {"#n": "name"},
        {
            ":p": {"S": "Ann"},
            ":lo": {"N": "1"},
            ":hi": {"N": "3"},
            ":t": {"S": "S"},
            ":x": {"S": "n"},
            ":in": {"N": "2"},
        },
    )
    item = {"name": {"S": "Ann"}, "n": {"N": "2"}}
    for text in [
        "begins_with(#n, :p)",
        "contains(#n, :x)",
        "attribute_type(#n, :t)",
        "size(#n) = :hi",
        "n BETWEEN :lo AND :hi",
        "n IN (:in, :lo)",
        "NOT n = :lo",
        "(n = :in OR n = :lo) AND #n <> :x",
    ]:
        assert ev.evaluate(expr.condition(text, nm), item, nm), text


def test_missing_attribute_makes_a_comparison_false() -> None:
    nm = names({}, {":v": {"N": "1"}})
    assert not ev.evaluate(expr.condition("missing = :v", nm), {}, nm)
    assert not ev.evaluate(expr.condition("missing > :v", nm), {}, nm)


@pytest.mark.parametrize("text", ["a = $", "a.", "a[x] = :v", "(a = :v", "a = :v OR"])
def test_bad_conditions_are_refused(text: str) -> None:
    nm = names({}, {":v": {"N": "1"}})
    assert refusal(lambda: expr.condition(text, nm)) == "ValidationException"


def test_unknown_and_unused_references_are_refused() -> None:
    nm = names({"#a": "a"}, {":v": {"N": "1"}})
    assert refusal(lambda: expr.condition("#zz = :v", nm)) == "ValidationException"
    assert refusal(lambda: expr.condition("a = :missing", nm)) == "ValidationException"
    expr.condition("#a = :v", nm)
    nm.used = set()
    assert refusal(lambda: nm.check_all_used()) == "ValidationException"


def test_long_expressions_are_refused() -> None:
    nm = names()
    text = " AND ".join(["attribute_exists(a)"] * 400)
    assert refusal(lambda: expr.condition(text, nm)) == "ValidationException"


def test_update_actions_apply_in_order() -> None:
    nm = names({"#c": "count", "#l": "list"}, {":one": {"N": "1"}, ":l": {"L": [{"S": "b"}]}})
    item = {"count": {"N": "2"}, "list": {"L": [{"S": "a"}]}, "gone": {"S": "z"}}
    actions = expr.update("SET #c = #c + :one, #l = list_append(#l, :l) REMOVE gone", nm)
    result = ev.update_item(item, actions, nm)
    assert result == {"count": {"N": "3"}, "list": {"L": [{"S": "a"}, {"S": "b"}]}}
    assert item["count"] == {"N": "2"}


def test_update_add_and_delete_on_sets_and_numbers() -> None:
    nm = names({}, {":one": {"N": "2"}, ":tags": {"SS": ["x"]}})
    item = {"n": {"N": "1"}, "tags": {"SS": ["x", "y"]}}
    actions = expr.update("ADD n :one DELETE tags :tags", nm)
    assert ev.update_item(item, actions, nm) == {"n": {"N": "3"}, "tags": {"SS": ["y"]}}


def test_update_refusals() -> None:
    nm = names({}, {":s": {"S": "x"}})
    assert (
        refusal(lambda: ev.update_item({"n": {"N": "1"}}, expr.update("ADD n :s", nm), nm))
        == "ValidationException"
    )
    assert refusal(lambda: expr.update("SET a = :s SET b = :s", nm)) == "ValidationException"
    assert refusal(lambda: expr.update("PUT a = :s", nm)) == "ValidationException"


def test_projection_keeps_nested_paths() -> None:
    nm = names({"#x": "x"})
    item = {"a": {"S": "1"}, "b": {"M": {"c": {"N": "2"}, "d": {"N": "3"}}}, "x": {"S": "4"}}
    paths = expr.projection("a, b.c, #x", nm)
    assert ev.project(item, paths) == {
        "a": {"S": "1"},
        "b": {"M": {"c": {"N": "2"}}},
        "x": {"S": "4"},
    }


def test_legacy_forms_become_the_same_trees() -> None:
    expected = legacy.expected({"Expected": {"a": {"Exists": False}}})
    assert expected is not None
    assert ev.evaluate(expected, {}, names())
    scan = legacy.scan_filter(
        {
            "ScanFilter": {
                "a": {
                    "ComparisonOperator": "BETWEEN",
                    "AttributeValueList": [{"N": "1"}, {"N": "3"}],
                }
            }
        }
    )
    assert scan is not None
    assert ev.evaluate(scan, {"a": {"N": "2"}}, names())
    assert not ev.evaluate(scan, {"a": {"N": "9"}}, names())
    actions = legacy.attribute_updates(
        {"AttributeUpdates": {"a": {"Action": "ADD", "Value": {"N": "2"}}}}
    )
    assert ev.update_item({"a": {"N": "1"}}, actions, names()) == {"a": {"N": "3"}}


def test_legacy_refusals() -> None:
    assert (
        refusal(lambda: legacy.expected({"Expected": {"a": {"ComparisonOperator": "XX"}}}))
        == "ValidationException"
    )
    assert (
        refusal(lambda: legacy.attribute_updates({"AttributeUpdates": {"a": {"Action": "NOPE"}}}))
        == "ValidationException"
    )


def test_key_condition_splits_into_partition_and_sort() -> None:
    table = DynamoTable(
        key_schema=[
            {"AttributeName": "pk", "KeyType": "HASH"},
            {"AttributeName": "sk", "KeyType": "RANGE"},
        ],
        attribute_definitions=[],
    )
    target = read.Target(table, None)
    nm = names({"#p": "pk"}, {":p": {"S": "a"}, ":s": {"S": "b"}})
    node = expr.key_condition("#p = :p AND begins_with(sk, :s)", nm)
    hash_value, sort = read.key_condition(node, target, nm, {"pk": "S", "sk": "S"})
    assert hash_value == {"S": "a"}
    assert sort is not None and sort[0] == "fn"


def test_key_condition_refuses_a_non_key_attribute() -> None:
    table = DynamoTable(
        key_schema=[{"AttributeName": "pk", "KeyType": "HASH"}], attribute_definitions=[]
    )
    nm = names({}, {":p": {"S": "a"}, ":v": {"N": "1"}})
    node = expr.key_condition("pk = :p AND other = :v", nm)
    assert (
        refusal(lambda: read.key_condition(node, read.Target(table, None), nm, {"pk": "S"}))
        == "ValidationException"
    )
