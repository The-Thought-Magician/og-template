"""Oracle's Logging query language, read into its tree: the operators, the values, the names and
the refusals the parser makes. Nothing runs here; the evaluation is in the lql_eval tests."""

import pytest

from app.cloud.monitor import oracle_lql as lql
from app.cloud.monitor.common import Problem

FIELD_N = ("field", ("n",))


def ops_of(text: str) -> tuple[tuple[object, ...], ...]:
    return lql.parse(text).ops


def test_two_streams_separated_by_a_comma_are_read_in_order() -> None:
    query = lql.parse('search "a", "b" | count')
    assert query.streams == ("a", "b")
    assert query.ops == (("count",),)


def test_a_dotted_path_reads_as_nested_field_names_and_a_quoted_part_is_a_name() -> None:
    ops = ops_of('search "x" | where source."host name" = \'h\'')
    assert ops == (("where", ("cmp", "==", ("field", ("source", "host name")), ("lit", "h"))),)


def test_a_quoted_alias_names_a_column_with_spaces() -> None:
    ops = ops_of('search "x" | extend n as "the count"')
    assert ops == (("extend", ((FIELD_N, "the count"),)),)


def test_an_alias_that_is_a_number_is_refused() -> None:
    with pytest.raises(Problem, match="expected a name"):
        lql.parse('search "x" | extend n as 3')


def test_a_character_that_no_token_takes_is_refused_where_it_sits() -> None:
    with pytest.raises(Problem, match="unexpected character"):
        lql.parse('search "x" | where n ~ 1')


def test_an_open_parenthesis_without_its_close_is_refused() -> None:
    with pytest.raises(Problem, match=r"expected '\)'"):
        lql.parse('search "x" | where (n = 1')


def test_top_without_by_is_refused() -> None:
    with pytest.raises(Problem, match="expected 'by'"):
        lql.parse('search "x" | top 2 n by n')


def test_summarize_without_as_is_refused() -> None:
    with pytest.raises(Problem, match="expected 'as'"):
        lql.parse('search "x" | summarize count() n')


def test_an_interval_literal_reads_as_an_interval_value() -> None:
    ops = ops_of('search "x" | extend rounddown(datetime, 1h) as b')
    call = ("call", "rounddown", (("field", ("datetime",)), ("interval", "1h")))
    assert ops == (("extend", ((call, "b"),)),)


def test_an_array_literal_reads_its_items_in_order() -> None:
    ops = ops_of('search "x" | where n == [1, 2]')
    assert ops == (("where", ("cmp", "==", FIELD_N, ("array", (("lit", 1), ("lit", 2))))),)


def test_an_empty_array_literal_reads_as_an_empty_array() -> None:
    ops = ops_of('search "x" | where n == []')
    assert ops == (("where", ("cmp", "==", FIELD_N, ("array", ()))),)


def test_a_quoted_text_in_an_expression_names_a_field() -> None:
    ops = ops_of('search "x" | where "my field" = 1')
    assert ops == (("where", ("cmp", "==", ("field", ("my field",)), ("lit", 1))),)


def test_true_false_and_null_read_as_their_literal_values() -> None:
    ops = ops_of('search "x" | extend true as a, false as b, null as c')
    assert ops == (("extend", ((("lit", True), "a"), (("lit", False), "b"), (("lit", None), "c"))),)


def test_parentheses_group_an_expression_before_the_operators_outside_it() -> None:
    ops = ops_of('search "x" | extend (1 + 2) * 3 as n')
    expected = ("arith", "*", ("arith", "+", ("lit", 1), ("lit", 2)), ("lit", 3))
    assert ops == (("extend", ((expected, "n"),)),)


def test_a_minus_in_front_of_a_value_negates_it() -> None:
    ops = ops_of('search "x" | extend -n as m')
    assert ops == (("extend", ((("neg", FIELD_N), "m"),)),)


def test_multiplication_division_and_modulo_group_left_to_right() -> None:
    ops = ops_of('search "x" | extend n * 2 / 3 % 4 as m')
    expected = (
        "arith",
        "%",
        ("arith", "/", ("arith", "*", FIELD_N, ("lit", 2)), ("lit", 3)),
        ("lit", 4),
    )
    assert ops == (("extend", ((expected, "m"),)),)


def test_addition_and_subtraction_group_left_to_right() -> None:
    ops = ops_of('search "x" | extend n + 1 - 2 as m')
    expected = ("arith", "-", ("arith", "+", FIELD_N, ("lit", 1)), ("lit", 2))
    assert ops == (("extend", ((expected, "m"),)),)


def test_a_pattern_is_compared_only_with_equal_or_not_equal() -> None:
    with pytest.raises(Problem, match="a pattern is compared with = or !="):
        lql.parse('search "x" | where n < "a*"')


@pytest.mark.parametrize(
    ("text", "operator"),
    [("n >= 3", ">="), ("n > 3", ">"), ("n <= 3", "<="), ("n < 3", "<"), ("n != 3", "!=")],
)
def test_an_ordering_comparison_keeps_its_own_operator(text: str, operator: str) -> None:
    ops = ops_of(f'search "x" | where {text}')
    assert ops == (("where", ("cmp", operator, FIELD_N, ("lit", 3))),)


def test_not_negates_the_condition_after_it() -> None:
    ops = ops_of('search "x" | where not n = 1')
    assert ops == (("where", ("not", ("cmp", "==", FIELD_N, ("lit", 1)))),)


def test_and_and_or_join_their_conditions() -> None:
    assert ops_of('search "x" | where a = 1 and b = 2') == (
        (
            "where",
            (
                "and",
                ("cmp", "==", ("field", ("a",)), ("lit", 1)),
                ("cmp", "==", ("field", ("b",)), ("lit", 2)),
            ),
        ),
    )
    assert ops_of('search "x" | where a = 1 or b = 2') == (
        (
            "where",
            (
                "or",
                ("cmp", "==", ("field", ("a",)), ("lit", 1)),
                ("cmp", "==", ("field", ("b",)), ("lit", 2)),
            ),
        ),
    )


def test_summarize_with_an_unknown_aggregate_is_refused() -> None:
    with pytest.raises(Problem, match="expected count, sum, avg, min or max"):
        lql.parse('search "x" | summarize foo(n) as x')


def test_sort_is_ascending_unless_desc_is_given() -> None:
    assert ops_of('search "x" | sort by n asc') == (("sort", FIELD_N, False),)
    assert ops_of('search "x" | sort by n desc') == (("sort", FIELD_N, True),)


def test_a_condition_with_no_where_word_filters_like_where() -> None:
    assert ops_of('search "x" | n = 1') == (("where", ("cmp", "==", FIELD_N, ("lit", 1))),)


def test_a_query_with_more_than_the_token_limit_is_refused() -> None:
    text = 'search "x" | where ' + " and ".join(["n = 1"] * 200)
    with pytest.raises(Problem, match="at most 600 tokens"):
        lql.parse(text)


def test_split_filter_takes_only_the_where_operators_before_the_first_other_operator() -> None:
    query = lql.parse('search "x" | where n = 1 | count | where m = 2')
    leading, rest = lql.split_filter(query)
    assert leading == [("cmp", "==", FIELD_N, ("lit", 1))]
    assert rest == (("count",), ("where", ("cmp", "==", ("field", ("m",)), ("lit", 2))))
