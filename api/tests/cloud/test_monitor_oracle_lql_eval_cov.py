"""Oracle's Logging query language, run over rows: the comparisons, arithmetic, functions,
conditions, sorting and summaries, and what each does with a missing field or a wrong type."""

from typing import Any

import pytest

from app.cloud.monitor import oracle_lql as lql
from app.cloud.monitor import oracle_lql_eval
from app.cloud.monitor.budget import Budget
from app.cloud.monitor.common import Problem


def rows_of(text: str, rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return oracle_lql_eval.run(lql.parse(text).ops, rows, Budget())


def test_a_missing_field_reads_as_none_so_its_row_is_not_kept_by_a_comparison() -> None:
    rows = [{"n": 1}, {"m": 2}]
    assert rows_of('search "x" | where n = 1', rows) == [{"n": 1}]
    assert rows_of('search "x" | where n != 1', rows) == []


def test_a_nested_path_through_a_value_that_is_not_an_object_reads_as_none() -> None:
    rows = [{"a": {"b": 1}}, {"a": 5}, {}]
    assert rows_of('search "x" | where a.b = 1', rows) == [{"a": {"b": 1}}]


def test_ordering_comparisons_keep_the_numbers_that_pass_and_drop_the_rest() -> None:
    rows = [{"n": 1}, {"n": 2}, {"n": 3}, {}]
    assert rows_of('search "x" | where n > 1', rows) == [{"n": 2}, {"n": 3}]
    assert rows_of('search "x" | where n >= 2', rows) == [{"n": 2}, {"n": 3}]
    assert rows_of('search "x" | where n < 2', rows) == [{"n": 1}]
    assert rows_of('search "x" | where n <= 2', rows) == [{"n": 1}, {"n": 2}]
    assert rows_of('search "x" | where n == 2', rows) == [{"n": 2}]
    assert rows_of('search "x" | where n != 2', rows) == [{"n": 1}, {"n": 3}]


def test_a_text_compared_with_a_number_with_an_ordering_is_dropped_not_raised() -> None:
    rows = [{"s": "a"}, {"s": "b"}]
    assert rows_of('search "x" | where s < 3', rows) == []


def test_arithmetic_works_on_numbers_and_gives_none_for_a_zero_divisor_or_text() -> None:
    row = {"n": 6, "s": "x"}
    out = rows_of(
        'search "x" | extend n + 1 as a, n - 1 as b, n * 2 as c, n / 4 as d, n % 4 as e,'
        " n / 0 as f, n % 0 as g, s + 1 as h",
        [row],
    )
    assert out == [
        {
            "n": 6,
            "s": "x",
            "a": 7,
            "b": 5,
            "c": 12,
            "d": 1.5,
            "e": 2,
            "f": None,
            "g": None,
            "h": None,
        }
    ]


def test_minus_negates_a_number_and_gives_none_for_text() -> None:
    out = rows_of('search "x" | extend -n as a, -s as b', [{"n": 6, "s": "x"}])
    assert out[0]["a"] == -6
    assert out[0]["b"] is None


def test_and_needs_both_sides_true_and_or_needs_either() -> None:
    rows = [{"n": 1}, {"n": 2}]
    assert rows_of('search "x" | where n = 1 and n = 2', rows) == []
    assert rows_of('search "x" | where n = 1 or n = 2', rows) == rows


def test_not_keeps_a_row_whose_condition_is_not_true() -> None:
    rows = [{"n": 1}, {"n": 2}, {}]
    assert rows_of('search "x" | where not n = 1', rows) == [{"n": 2}, {}]


def test_a_pattern_matches_text_and_is_never_met_by_a_number() -> None:
    rows = [{"s": "ERROR disk", "n": 5}, {"s": "INFO ok", "n": 6}]
    assert rows_of('search "x" | where s = "ERROR*"', rows) == [rows[0]]
    assert rows_of('search "x" | where s != "ERROR*"', rows) == [rows[1]]
    assert rows_of('search "x" | where n = "*"', rows) == []


def test_text_functions_give_their_text_and_none_for_the_wrong_type() -> None:
    row = {"s": "Ab", "n": 5, "items": [1, 2]}
    out = rows_of(
        'search "x" | extend lower(s) as lo, upper(s) as up, tostring(n) as txt,'
        " length(s) as len_s, length(items) as len_items, length(n) as len_n,"
        " lower(n) as low_n, upper(n) as up_n, tostring(missing) as gone",
        [row],
    )
    assert out == [
        {
            **row,
            "lo": "ab",
            "up": "AB",
            "txt": "5",
            "len_s": 2,
            "len_items": 2,
            "len_n": None,
            "low_n": None,
            "up_n": None,
            "gone": None,
        }
    ]


def test_rounddown_floors_a_time_to_its_interval_whether_given_as_text_or_as_a_number() -> None:
    row = {"t": "2027-01-01T13:45:00.000Z"}
    out = rows_of(
        "search \"x\" | extend rounddown(t, '1h') as hour, rounddown(t, 1h) as hour2", [row]
    )
    assert out[0]["hour"] == "2027-01-01T13:00:00.000Z"
    assert out[0]["hour2"] == "2027-01-01T13:00:00.000Z"


@pytest.mark.parametrize("interval", ["0m", "5x"])
def test_rounddown_refuses_an_interval_that_is_not_a_positive_number_of_units(
    interval: str,
) -> None:
    with pytest.raises(Problem):
        rows_of(f"search \"x\" | extend rounddown(t, '{interval}') as hour", [{"t": "2027-01-01"}])


def test_rounddown_gives_none_for_a_value_that_is_not_a_time() -> None:
    out = rows_of(
        "search \"x\" | extend rounddown(n, '1m') as a, rounddown(t, '1m') as b",
        [{"n": 5, "t": "not a time"}],
    )
    assert out[0]["a"] is None
    assert out[0]["b"] is None


def test_a_function_called_with_the_wrong_number_of_arguments_is_refused() -> None:
    with pytest.raises(Problem, match="takes other arguments"):
        rows_of('search "x" | extend length() as x', [{"n": 1}])


def test_a_sort_descending_puts_the_missing_values_last() -> None:
    rows = [{"n": 2}, {}, {"n": 5}]
    out = rows_of('search "x" | sort by n desc', rows)
    assert out == [{"n": 5}, {"n": 2}, {}]


def test_a_sort_keeps_numbers_in_front_of_texts_and_other_values_without_raising() -> None:
    rows = [{"v": "b"}, {"v": 5}, {"v": True}, {"v": [1]}, {"v": 2}]
    out = rows_of('search "x" | sort by v', rows)
    assert [row["v"] for row in out][:2] == [2, 5]
    assert len(out) == 5


def test_top_keeps_the_largest_rows_by_the_expression() -> None:
    rows = [{"n": 2}, {"n": 5}, {"n": 7}, {}]
    assert rows_of('search "x" | top 2 by n', rows) == [{"n": 7}, {"n": 5}]


def test_a_count_over_no_rows_is_one_row_of_zero() -> None:
    assert rows_of('search "x" | summarize count() as c', []) == [{"c": 0}]


def test_summaries_count_sum_average_and_bound_the_numbers_and_skip_the_text() -> None:
    rows = [{"n": 2}, {"n": 5}, {"n": "x"}, {}]
    assert rows_of('search "x" | summarize count() as c', rows) == [{"c": 4}]
    assert rows_of('search "x" | summarize sum(n) as t', rows) == [{"t": 7}]
    assert rows_of('search "x" | summarize avg(n) as a', rows) == [{"a": 3.5}]
    assert rows_of('search "x" | summarize min(n) as lo', rows) == [{"lo": 2}]
    assert rows_of('search "x" | summarize max(n) as hi', rows) == [{"hi": 5}]


def test_a_sum_over_rows_with_no_numbers_is_none() -> None:
    assert rows_of('search "x" | summarize sum(s) as t', [{"s": "a"}]) == [{"t": None}]


def test_a_summary_by_a_field_gives_one_row_per_value() -> None:
    rows = [{"k": "a", "n": 1}, {"k": "b", "n": 2}, {"k": "a", "n": 4}]
    out = rows_of('search "x" | summarize sum(n) as t by k as key', rows)
    assert out == [{"key": "a", "t": 5}, {"key": "b", "t": 2}]


def test_an_array_literal_evaluates_to_the_list_of_its_values() -> None:
    out = rows_of('search "x" | extend [1, n] as arr', [{"n": 3}])
    assert out[0]["arr"] == [1, 3]
