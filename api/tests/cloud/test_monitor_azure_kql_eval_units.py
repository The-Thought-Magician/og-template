"""Azure's query language, evaluated without the database: each function and operator on a null, a
text, a time or a number that it cannot take, the three-valued `and` and `or`, the regular
expression results that a row takes from its read, and the expressions that cannot be evaluated.
A regular expression is matched by a stand-in here, so no process is started. No cloud is called."""

from datetime import UTC, datetime, timedelta
from typing import Any, cast

import pytest

from app.cloud.monitor import azure_kql, azure_kql_eval
from app.cloud.monitor.budget import Budget
from app.cloud.monitor.common import Problem
from app.cloud.monitor.patterns import Matcher

NOW = datetime(2027, 1, 1, 12, 0, tzinfo=UTC)
ROW: dict[str, Any] = {"Name": "Alpha", "Size": 7, "Empty": None, "Level": "Error"}


def env() -> azure_kql_eval.Env:
    return azure_kql_eval.Env(now=NOW)


def node_of(text: str) -> tuple[Any, ...]:
    return azure_kql.parse(f"T | where {text}").ops[0][1]


def evaluated(text: str, row: dict[str, Any] | None = None) -> Any:
    return azure_kql_eval.value(node_of(text), ROW if row is None else row, env(), 0)


def call(name: str, *args: Any) -> Any:
    return azure_kql_eval._call(name, list(args), env())


def refused(action: Any) -> Problem:
    with pytest.raises(Problem) as raised:
        action()
    return raised.value


def test_text_reads_nulls_as_empty_and_dictionaries_as_json() -> None:
    assert azure_kql_eval._text(None) == ""
    assert azure_kql_eval._text({"b": 1, "a": [2]}) == '{"a": [2], "b": 1}'
    assert azure_kql_eval._text(3) == "3"


@pytest.mark.parametrize(
    ("left", "right", "expected"),
    [
        (False, None, False),
        (None, True, None),
        (True, True, True),
        (True, False, False),
    ],
)
def test_and_is_false_if_either_side_is(left: Any, right: Any, expected: Any) -> None:
    assert azure_kql_eval._and(left, right) is expected


@pytest.mark.parametrize(
    ("left", "right", "expected"),
    [
        (True, None, True),
        (None, False, None),
        (False, False, False),
        (False, True, True),
    ],
)
def test_or_is_true_if_either_side_is(left: Any, right: Any, expected: Any) -> None:
    assert azure_kql_eval._or(left, right) is expected


def test_an_or_in_a_where_keeps_the_rows_either_side_accepts() -> None:
    assert evaluated("Size == 1 or Name == 'Alpha'") is True
    assert evaluated("Size == 1 or Name == 'Beta'") is False
    assert evaluated("Empty == 1 or Size == 7") is True


def test_a_time_function_that_cannot_take_its_value_gives_nothing() -> None:
    assert call("ago", 5) is None
    assert call("ago", timedelta(days=10**8)) is None
    assert call("datetime", "not a time") is None
    assert call("ago", timedelta(hours=1)) == NOW - timedelta(hours=1)


def test_number_and_text_conversions_give_nothing_they_cannot_read() -> None:
    assert call("toint", "x") is None
    assert call("toint", float("inf")) is None
    assert call("toreal", "x") is None
    assert call("toint", "12") == 12


def test_the_empty_tests_and_the_count_of_a_text() -> None:
    assert call("isnotempty", "x") is True
    assert call("isnotempty", "") is False
    assert call("strlen", None) is None


def test_arithmetic_with_a_null_or_a_time_follows_the_time_rules() -> None:
    assert azure_kql_eval._arith("+", None, 1) is None
    assert azure_kql_eval._arith("+", 1, None) is None
    assert azure_kql_eval._arith("+", NOW, timedelta(hours=1)) == NOW + timedelta(hours=1)
    assert azure_kql_eval._arith("-", NOW, timedelta(hours=1)) == NOW - timedelta(hours=1)
    assert azure_kql_eval._arith("-", NOW, NOW - timedelta(days=1)) == timedelta(days=1)
    assert azure_kql_eval._arith("+", NOW, timedelta(days=10**8)) is None
    assert azure_kql_eval._arith("-", NOW, timedelta(days=-(10**8))) is None
    assert azure_kql_eval._arith("+", "a", 1) is None


def test_division_by_zero_gives_nothing_and_division_works() -> None:
    assert evaluated("Size / 0 == 1") is None
    assert azure_kql_eval._arith("/", 7, 2) == 3.5
    assert azure_kql_eval._arith("/", 7, 0) is None


def test_a_text_word_on_a_null_gives_nothing() -> None:
    assert evaluated("Empty has 'x'") is None
    assert azure_kql_eval._text_op("has", None, "x") is None


def test_in_and_between_on_a_null_or_an_unlike_value_give_nothing() -> None:
    assert azure_kql_eval.value(node_of("Empty in (1, 2)"), ROW, env(), 0) is None
    assert azure_kql_eval.value(node_of("Empty between (1 .. 2)"), ROW, env(), 0) is None
    assert azure_kql_eval.value(node_of("Name between (1 .. 2)"), ROW, env(), 0) is None
    assert evaluated("Size in (1, 7)") is True


def test_a_comparison_between_unlike_values_is_not_true() -> None:
    assert evaluated("Name < 5") is None
    assert evaluated("Size > 3") is True


def test_a_regular_expression_result_is_read_for_its_row() -> None:
    match = node_of("Name matches regex 'a'")
    flags = {id(match): [True, False]}
    test_env = azure_kql_eval.Env(now=NOW, flags=flags)
    assert azure_kql_eval.value(match, ROW, test_env, 0) is True
    assert azure_kql_eval.value(match, ROW, test_env, 1) is False


def test_an_expression_that_is_not_known_is_refused() -> None:
    error = refused(lambda: azure_kql_eval.value(("mystery",), ROW, env(), 0))
    assert error.kind == "invalid"


def test_a_regular_expression_outside_a_read_is_refused() -> None:
    match = node_of("Name matches regex 'a'")
    error = refused(lambda: azure_kql_eval.value(match, ROW, env(), 0))
    assert error.kind == "invalid"


class FakeMatcher:
    """Stands in for the process that runs a regular expression: a row matches when its text has
    the letter a."""

    async def matches(self, subjects: list[str], budget: Budget) -> list[bool]:
        return ["a" in subject for subject in subjects]


async def test_the_flags_of_a_read_take_each_regular_expression_over_the_rows() -> None:
    expression = node_of("Name matches regex 'a' and Size > 3")
    [match] = azure_kql.match_nodes(expression)
    matcher = cast(Matcher, FakeMatcher())
    test_env = azure_kql_eval.Env(now=NOW, matchers={id(match): matcher})
    rows = [{"Name": "Alpha", "Size": 7}, {"Name": "Echo", "Size": 7}, {"Name": "Ab", "Size": 1}]
    kept = await azure_kql_eval.flags(expression, rows, test_env, Budget())
    assert kept == [True, False, False]
    assert await azure_kql_eval.flags(expression, [], test_env, Budget()) == []


def test_the_columns_of_rows_without_a_time_keep_their_order() -> None:
    assert azure_kql_eval.columns_of([{"B": 1, "A": 2}], None) == ["B", "A"]
    assert azure_kql_eval.columns_of([{"A": 1, "TimeGenerated": NOW}], None) == [
        "TimeGenerated",
        "A",
    ]
