"""DynamoDB's older (non-expression) request forms, pure: Expected, ScanFilter, QueryFilter,
KeyConditions and AttributeUpdates become the same trees and actions as the expression forms, so
each operator is checked against an item here, with no database and no server."""

from typing import Any

import pytest

from app.cloud.call import Refused
from app.cloud.data import amazon_eval as ev
from app.cloud.data import amazon_expr as expr
from app.cloud.data import amazon_legacy as legacy

ITEM: dict[str, Any] = {
    "name": {"S": "banana"},
    "count": {"N": "4"},
    "tags": {"SS": ["red", "blue"]},
}
NAMES = expr.Names(names={}, values={})


def comparison(operator: str, values: list[Any], attr: str = "count") -> dict[str, Any]:
    entry: dict[str, Any] = {"ComparisonOperator": operator}
    if values or operator not in ("NULL", "NOT_NULL"):
        entry["AttributeValueList"] = values
    return {"ScanFilter": {attr: entry}}


def holds(request: dict[str, Any]) -> bool:
    node = legacy.scan_filter(request)
    assert node is not None
    return ev.evaluate(node, ITEM, NAMES)


def test_comparison_operators_match_the_expression_forms() -> None:
    cases = [
        (comparison("EQ", [{"N": "4"}]), True),
        (comparison("NE", [{"N": "4"}]), False),
        (comparison("NE", [{"N": "5"}]), True),
        (comparison("LE", [{"N": "4"}]), True),
        (comparison("LT", [{"N": "4"}]), False),
        (comparison("GE", [{"N": "5"}]), False),
        (comparison("GT", [{"N": "3"}]), True),
        (comparison("IN", [{"N": "1"}, {"N": "4"}]), True),
        (comparison("IN", [{"N": "1"}]), False),
        (comparison("BETWEEN", [{"N": "3"}, {"N": "5"}]), True),
        (comparison("BETWEEN", [{"N": "5"}, {"N": "9"}]), False),
        (comparison("NULL", [], "missing"), True),
        (comparison("NULL", [], "count"), False),
        (comparison("NOT_NULL", [], "count"), True),
        (comparison("NOT_NULL", [], "missing"), False),
        (comparison("BEGINS_WITH", [{"S": "ban"}], "name"), True),
        (comparison("CONTAINS", [{"S": "nan"}], "name"), True),
        (comparison("NOT_CONTAINS", [{"S": "nan"}], "name"), False),
        (comparison("NOT_CONTAINS", [{"S": "xyz"}], "name"), True),
        (comparison("CONTAINS", [{"S": "red"}], "tags"), True),
    ]
    for request, expected in cases:
        assert holds(request) is expected, request


def test_exists_and_the_plain_value_form() -> None:
    assert holds({"ScanFilter": {"name": {"Exists": True}}}) is True
    assert holds({"ScanFilter": {"missing": {"Exists": False}}}) is True
    assert holds({"ScanFilter": {"missing": {"Exists": True}}}) is False
    assert holds({"ScanFilter": {"name": {"Value": {"S": "banana"}}}}) is True
    assert holds({"ScanFilter": {"name": {"Value": {"S": "apple"}}}}) is False


@pytest.mark.parametrize(
    "request_body",
    [
        {"ScanFilter": {"count": {"ComparisonOperator": "FROB", "AttributeValueList": []}}},
        {"ScanFilter": {"count": {"ComparisonOperator": "EQ", "AttributeValueList": []}}},
        {"ScanFilter": {"count": {"ComparisonOperator": "EQ", "AttributeValueList": [1, 2]}}},
        {"ScanFilter": {"count": {"ComparisonOperator": "BETWEEN", "AttributeValueList": [1]}}},
        {"ScanFilter": {"count": {"ComparisonOperator": "IN", "AttributeValueList": "x"}}},
        {"ScanFilter": {"count": {"Exists": "yes"}}},
        {"ScanFilter": {"count": {"ComparisonOperator": "BEGINS_WITH"}}},
        {
            "ScanFilter": {"count": {"Exists": True}},
            "ConditionalOperator": "XOR",
        },
    ],
)
def test_malformed_scan_filters_are_refused(request_body: dict[str, Any]) -> None:
    with pytest.raises(Refused) as caught:
        legacy.scan_filter(request_body)
    assert caught.value.code == "ValidationException"


def test_conditional_operator_joins_the_tests() -> None:
    both = {
        "ScanFilter": {
            "count": {"ComparisonOperator": "EQ", "AttributeValueList": [{"N": "9"}]},
            "name": {"Exists": True},
        },
        "ConditionalOperator": "OR",
    }
    assert holds(both) is True
    joined = both | {"ConditionalOperator": "AND"}
    assert holds(joined) is False
    assert legacy.scan_filter({}) is None
    assert legacy.scan_filter({"ScanFilter": {}}) is None


def test_expected_uses_the_same_tests() -> None:
    node = legacy.expected(
        {
            "Expected": {
                "name": {"ComparisonOperator": "BEGINS_WITH", "AttributeValueList": [{"S": "ba"}]},
                "missing": {"Exists": False},
            }
        }
    )
    assert node is not None
    assert ev.evaluate(node, ITEM, NAMES) is True
    assert legacy.expected({}) is None


def test_key_conditions_with_each_operator() -> None:
    node = legacy.key_conditions(
        {
            "KeyConditions": {
                "pk": {"ComparisonOperator": "EQ", "AttributeValueList": [{"S": "p"}]},
                "sk": {
                    "ComparisonOperator": "BETWEEN",
                    "AttributeValueList": [{"N": "1"}, {"N": "3"}],
                },
            }
        }
    )
    assert node is not None
    assert legacy.key_conditions({}) is None
    for operator, values in (
        ("LT", [{"S": "b"}]),
        ("GE", [{"S": "b"}]),
        ("BEGINS_WITH", [{"S": "b"}]),
    ):
        single = legacy.key_conditions(
            {
                "KeyConditions": {
                    "sk": {"ComparisonOperator": operator, "AttributeValueList": values}
                }
            }
        )
        assert single is not None


@pytest.mark.parametrize(
    "entry",
    [
        {"ComparisonOperator": "IN", "AttributeValueList": [{"S": "a"}]},
        {"ComparisonOperator": "EQ", "AttributeValueList": [{"S": "a"}, {"S": "b"}]},
        {"ComparisonOperator": "BETWEEN", "AttributeValueList": [{"S": "a"}]},
        {"ComparisonOperator": "EQ", "AttributeValueList": "a"},
    ],
)
def test_key_conditions_that_are_not_held_are_refused(entry: dict[str, Any]) -> None:
    with pytest.raises(Refused) as caught:
        legacy.key_conditions({"KeyConditions": {"pk": entry}})
    assert caught.value.code == "ValidationException"


def test_attribute_updates_become_actions() -> None:
    actions = legacy.attribute_updates(
        {
            "AttributeUpdates": {
                "name": {"Action": "PUT", "Value": {"S": "new"}},
                "count": {"Action": "ADD", "Value": {"N": "2"}},
                "tags": {"Action": "DELETE", "Value": {"SS": ["red"]}},
                "gone": {"Action": "DELETE"},
                "other": {"Value": {"S": "default put"}},
            }
        }
    )
    by_name = {target[1][0][1]: (kind, value) for kind, target, value in actions}
    assert by_name["name"] == ("SET", ("const", {"S": "new"}))
    assert by_name["count"] == ("ADD", ("const", {"N": "2"}))
    assert by_name["tags"] == ("DELETE", ("const", {"SS": ["red"]}))
    assert by_name["gone"] == ("REMOVE", None)
    assert by_name["other"] == ("SET", ("const", {"S": "default put"}))
    assert legacy.attribute_updates({}) == []


@pytest.mark.parametrize(
    "entry",
    [
        {"Action": "PUT"},
        {"Action": "ADD"},
        {"Action": "SWAP", "Value": {"S": "x"}},
    ],
)
def test_attribute_update_entries_that_are_refused(entry: dict[str, Any]) -> None:
    with pytest.raises(Refused):
        legacy.attribute_updates({"AttributeUpdates": {"name": entry}})
