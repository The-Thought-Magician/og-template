"""Amazon's Logs Insights text, group names and filter numbers, without the database: a bar inside a
quote or a regex does not cut a command, a regex is refused at its parse when it will not run, a
group ARN gives its group name, a filter does not compare with NaN or infinity, and a message nested
too deep matches nothing. A filter reads and, or, not, like and parentheses, a stats or sort reads
its rows, and the refusals of a query that does not read are checked. No cloud is called."""

import json

import pytest

from app.cloud.monitor import amazon_filter, amazon_insights
from app.cloud.monitor.amazon_groups import group_name
from app.cloud.monitor.budget import Budget
from app.cloud.monitor.common import Problem


def test_a_bar_inside_a_regex_or_a_quote_does_not_cut_a_command() -> None:
    query = amazon_insights.parse(
        'filter @message like /a|b/ | filter @message like "x|y" | limit 3'
    )
    assert len(query.filters) == 2
    assert query.limit == 3
    assert query.regexes == [("a|b", ("field", "@message"))]


def test_an_escaped_quote_inside_a_text_keeps_the_text_whole() -> None:
    query = amazon_insights.parse('filter @message like "a\\"|b" | limit 1')
    assert len(query.filters) == 1
    assert query.limit == 1


@pytest.mark.parametrize(
    "text",
    [
        "filter @message like /(a/",
        "filter @message like /(a)\\1/",
        "filter @message like /(a+)+/",
        "filter @message like /((((((((((a))))))))))/",
    ],
)
def test_a_regex_that_will_not_run_is_malformed_at_the_parse(text: str) -> None:
    with pytest.raises(amazon_insights.Malformed):
        amazon_insights.parse(text)


def test_a_message_nested_too_deep_has_no_fields_from_its_body() -> None:
    assert amazon_insights._json_fields("[" * 200_000) == {}


def test_a_filter_message_nested_too_deep_matches_nothing() -> None:
    assert amazon_filter.compile_pattern("{ $.a = 1 }")("[" * 200_000) is False


@pytest.mark.parametrize("pattern", ["{ $.a = NaN }", "{ $.a > inf }"])
def test_a_filter_does_not_compare_with_nan_or_infinity(pattern: str) -> None:
    with pytest.raises(Problem) as refused:
        amazon_filter.compile_pattern(pattern)
    assert refused.value.kind == "invalid"


def test_a_group_arn_gives_the_name_up_to_the_first_colon() -> None:
    arn = "arn:aws:logs:us-east-1:000000000000:log-group:app:log-stream:s1"
    assert group_name({"logGroupName": arn}) == "app"
    assert (
        group_name({"logGroupIdentifier": "arn:aws:logs:us-east-1:000000000000:log-group:web:*"})
        == "web"
    )


@pytest.mark.parametrize(
    "value", ["arn:aws:s3:::bucket", "arn:aws:logs:us-east-1:000000000000:log-group:"]
)
def test_a_group_arn_that_is_not_ours_is_refused(value: str) -> None:
    with pytest.raises(Problem) as refused:
        group_name({"logGroupName": value})
    assert refused.value.kind == "invalid"


def _matches(query_text: str, row: dict[str, object]) -> bool:
    (node,) = amazon_insights.parse(query_text).filters
    return amazon_insights._evaluator(node, {}, 0)(row)


def test_a_filter_combines_comparisons_with_and_or_not_and_parentheses() -> None:
    text = 'filter (a = 1 or a = 2) and not b like "bye" and c = true'
    assert _matches(text, {"a": 1, "b": "hello", "c": True}) is True
    assert _matches(text, {"a": 2, "b": "bye", "c": True}) is False
    assert _matches(text, {"a": 3, "b": "hello", "c": True}) is False
    assert _matches(text, {"a": 1, "b": "hello", "c": False}) is False


def test_a_filter_with_or_is_true_when_either_side_is() -> None:
    assert _matches('filter a = 1 or b like "x"', {"a": 2, "b": "xy"}) is True
    assert _matches('filter a = 1 or b like "x"', {"a": 2, "b": "yy"}) is False


def test_a_not_like_is_true_when_the_text_is_absent() -> None:
    assert _matches('filter b not like "x"', {"b": "xy"}) is False
    assert _matches('filter b not like "x"', {"b": "zz"}) is True


@pytest.mark.parametrize(
    ("text", "message"),
    [
        ("filter ?", "cannot read"),
        ("filter (a = 1 b = 2)", "parenthesis is not closed"),
        ("filter a not = 1", "Expected like after not"),
        ("filter a b", "comparison operator is missing"),
        ("filter = 1", "value or a field is missing"),
        ("filter " + "(" * 13 + "a = 1" + ")" * 13, "nests too deep"),
    ],
)
def test_a_filter_that_does_not_read_is_refused(text: str, message: str) -> None:
    with pytest.raises(amazon_insights.Malformed, match=message):
        amazon_insights.parse(text)


def test_a_filter_nested_twelve_deep_still_reads() -> None:
    assert _matches("filter " + "(" * 12 + "a = 1" + ")" * 12, {"a": 1}) is True


def test_tokens_skip_spaces_and_refuse_a_character_that_is_not_one() -> None:
    assert amazon_insights._tokens("  a  =  1  ") == [("name", "a"), ("op", "="), ("num", "1")]
    assert amazon_insights._tokens("   ") == []
    with pytest.raises(amazon_insights.Malformed):
        amazon_insights._tokens('a = "unclosed')


def test_json_fields_give_paths_and_leave_out_lists_and_deep_values() -> None:
    assert amazon_insights._json_fields('{"a": {"b": 1}, "c": [1, 2], "d": "x"}') == {
        "a.b": 1,
        "d": "x",
    }
    deep: object = 1
    for _ in range(10):
        deep = {"k": deep}
    assert amazon_insights._json_fields(json.dumps(deep)) == {}


def test_a_sort_orders_rows_and_a_missing_value_reads_as_empty() -> None:
    query = amazon_insights.parse("fields a | sort a asc | limit 5")
    rows = [{"a": "c"}, {"a": "b"}, {}]
    out, _ = amazon_insights._shape(rows, query, 3, Budget())
    assert out == [[("a", "b")], [("a", "c")], [("a", "")]]
    desc = amazon_insights.parse("fields a | sort a desc")
    out, _ = amazon_insights._shape([{"a": "b"}, {"a": "c"}], desc, 2, Budget())
    assert out == [[("a", "c")], [("a", "b")]]


def test_an_aggregate_counts_per_group_key() -> None:
    query = amazon_insights.parse("stats count(*) by k")
    rows = [{"k": "x"}, {"k": "x"}, {"k": "y"}]
    assert amazon_insights._aggregate(rows, query) == [
        [("k", "x"), ("count(*)", "2")],
        [("k", "y"), ("count(*)", "1")],
    ]


def test_an_accumulator_takes_numbers_and_counts_what_it_is_told() -> None:
    total = amazon_insights._Accumulator()
    for row in ({"n": 2}, {"n": 4}, {"n": "x"}, {"n": True}, {}):
        total.add("sum", row, "n")
    assert total.result("sum") == 6.0
    assert total.result("avg") == 3.0
    assert total.result("min") == 2.0
    assert total.result("max") == 4.0
    counted = amazon_insights._Accumulator()
    counted.add("count", {"n": 1}, "n")
    counted.add("count", {}, "n")
    counted.add("count", {}, None)
    assert counted.result("count") == 2
    distinct = amazon_insights._Accumulator()
    for row in ({"x": "a"}, {"x": "a"}, {"x": "b"}, {}):
        distinct.add("count_distinct", row, "x")
    assert distinct.result("count_distinct") == 2
    empty = amazon_insights._Accumulator()
    assert empty.result("avg") is None
    assert empty.result("min") is None
    assert empty.result("max") is None
