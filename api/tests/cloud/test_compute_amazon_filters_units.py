"""Units of the Lambda event filters: the rule syntax, its refusals, and the split of a batch by the
filters.

No database and no container service: the rules are read and matched in memory.
"""

import json
from typing import Any

import pytest

from app.cloud.compute import amazon_event_filter as event_filter
from app.cloud.compute.amazon_event_filter import FilterError
from app.cloud.compute.amazon_event_poller import _split_by_filters


def crit(*patterns: Any) -> dict[str, Any]:
    return {"Filters": [{"Pattern": p if isinstance(p, str) else json.dumps(p)} for p in patterns]}


def body(value: Any) -> dict[str, Any]:
    """An SQS record whose body is the given text, as the poller makes it."""
    text = value if isinstance(value, str) else json.dumps(value)
    return {
        "messageId": "m1",
        "body": text,
        "messageAttributes": {},
        "eventSource": "aws:sqs",
    }


def fits(pattern: Any, record: dict[str, Any]) -> bool:
    return event_filter.keep([event_filter.parse(json.dumps(pattern))], record)


@pytest.mark.parametrize(
    ("pattern", "record", "expected"),
    [
        ({"body": {"City": ["Seattle"]}}, body({"City": "Seattle"}), True),
        ({"body": {"City": ["Seattle"]}}, body({"City": "Oslo"}), False),
        ({"body": {"City": ["Seattle", "Oslo"]}}, body({"City": "Oslo"}), True),
        ({"body": {"Temp": [{"numeric": [">", 10, "<=", 20]}]}}, body({"Temp": 20}), True),
        ({"body": {"Temp": [{"numeric": [">", 10, "<=", 20]}]}}, body({"Temp": 10}), False),
        ({"body": {"Temp": [{"numeric": ["=", 100]}]}}, body({"Temp": 100}), True),
        ({"body": {"Temp": [{"numeric": ["=", 100]}]}}, body({"Temp": "100"}), False),
        ({"body": {"Temp": [{"numeric": ["=", 100]}]}}, body({"Temp": 100.0}), True),
        ({"body": {"Day": [{"prefix": "mon"}]}}, body({"Day": "monday"}), True),
        ({"body": {"Day": [{"suffix": "day"}]}}, body({"Day": "monday"}), True),
        ({"body": {"Day": [{"suffix": "day"}]}}, body({"Day": 5}), False),
        ({"body": {"Name": [{"equals-ignore-case": "ALICE"}]}}, body({"Name": "alice"}), True),
        ({"body": {"Weather": [{"anything-but": ["Raining"]}]}}, body({"Weather": "Sun"}), True),
        (
            {"body": {"Weather": [{"anything-but": ["Raining"]}]}},
            body({"Weather": "Raining"}),
            False,
        ),
        ({"body": {"Weather": [{"anything-but": ["Raining"]}]}}, body({"Other": 1}), False),
        ({"body": {"Code": [{"exists": True}]}}, body({"Code": None}), True),
        ({"body": {"Code": [{"exists": False}]}}, body({"Other": 1}), True),
        ({"body": {"Code": [{"exists": True}]}}, body({"Other": 1}), False),
        ({"body": {"Pay": [None]}}, body({"Pay": None}), True),
        ({"body": {"Pay": [None]}}, body({"Other": None}), False),
        ({"body": {"Tag": [""]}}, body({"Tag": ""}), True),
        ({"body": {"Tag": [""]}}, body({"Tag": "x"}), False),
        ({"body": {"Ok": [True]}}, body({"Ok": True}), True),
        ({"body": {"Ok": [True]}}, body({"Ok": 1}), False),
        ({"body": {"Id": [300]}}, body({"Id": 300.0}), False),
        ({"eventSource": ["aws:sqs"]}, body("plain text"), True),
        ({"body": ["plain text"]}, body("plain text"), True),
        ({"body": ["plain text"]}, body("other"), False),
        ({"body": {"Size": [{"numeric": [">=", 1]}]}}, body("not json"), False),
        ({"$or": [{"body": {"A": [1]}}, {"body": {"B": [2]}}]}, body({"B": 2}), True),
        ({"$or": [{"body": {"A": [1]}}, {"body": {"B": [2]}}]}, body({"B": 3}), False),
        ({"body": {"Deep": {"Inner": ["x"]}}}, body({"Deep": {"Inner": "x"}}), True),
        ({"body": {"Deep": {"Inner": ["x"]}}}, body({"Deep": "x"}), False),
        ({"body": {"Leaf": [{"exists": True}]}}, body({"Leaf": {"k": 1}}), False),
    ],
)
def test_a_pattern_keeps_or_drops_a_record(
    pattern: Any, record: dict[str, Any], expected: bool
) -> None:
    assert fits(pattern, record) is expected


def test_with_no_filters_every_record_is_kept() -> None:
    assert event_filter.keep([], body({"any": 1})) is True


def test_filters_are_ored_together() -> None:
    compiled = event_filter.compile_all(
        [json.dumps({"body": {"A": [1]}}), json.dumps({"body": {"B": [2]}})]
    )
    assert event_filter.keep(compiled, body({"B": 2})) is True
    assert event_filter.keep(compiled, body({"C": 2})) is False


def test_from_criteria_reads_the_patterns_in_order() -> None:
    texts = event_filter.from_criteria(crit({"body": {"A": [1]}}, {"body": {"B": [2]}}))
    assert texts == [json.dumps({"body": {"A": [1]}}), json.dumps({"body": {"B": [2]}})]


def test_an_empty_criteria_means_no_filters() -> None:
    assert event_filter.from_criteria({}) == []
    assert event_filter.from_criteria(None) == []
    assert event_filter.view_of([]) is None


def test_the_view_gives_back_the_patterns_as_given() -> None:
    assert event_filter.view_of(['{"a": [1]}']) == {"Filters": [{"Pattern": '{"a": [1]}'}]}


@pytest.mark.parametrize(
    "raw",
    [
        "text",
        [],
        {"Filters": "no"},
        {"Filters": [], "Extra": 1},
        {"Filters": [{"Pattern": '{"a": [1]}', "Other": 1}]},
        {"Filters": [{}]},
        {"Filters": [{"Pattern": 5}]},
        {"Filters": [{"Pattern": "not json"}]},
        {"Filters": [{"Pattern": "[1]"}]},
        {"Filters": [{"Pattern": "{}"}]},
        {"Filters": [{"Pattern": '{"a": 1}'}]},
        {"Filters": [{"Pattern": '{"a": []}'}]},
        {"Filters": [{"Pattern": '{"a": [{"wildcard": "x*"}]}'}]},
        {"Filters": [{"Pattern": '{"a": [{"numeric": [">", 1, "=", 2]}]}'}]},
        {"Filters": [{"Pattern": '{"a": [{"numeric": [">", 1, "<", "2"]}]}'}]},
        {"Filters": [{"Pattern": '{"a": [{"numeric": ["<", 1, ">", 2]}]}'}]},
        {"Filters": [{"Pattern": '{"a": [{"numeric": ["~", 1]}]}'}]},
        {"Filters": [{"Pattern": '{"a": [{"numeric": [1]}]}'}]},
        {"Filters": [{"Pattern": '{"a": [{"exists": "yes"}]}'}]},
        {"Filters": [{"Pattern": '{"a": [{"prefix": 3}]}'}]},
        {"Filters": [{"Pattern": '{"a": [{"anything-but": []}]}'}]},
        {"Filters": [{"Pattern": '{"a": [{"anything-but": {"prefix": "x"}}]}'}]},
        {"Filters": [{"Pattern": '{"a": [[1]]}'}]},
        {"Filters": [{"Pattern": '{"$or": []}'}]},
        {"Filters": [{"Pattern": '{"$or": "x"}'}]},
        {"Filters": [{"Pattern": '{"a": ["x", "y", "z"]}'}] * 6},
    ],
)
def test_a_criteria_this_machine_does_not_accept_is_refused(raw: Any) -> None:
    with pytest.raises(FilterError):
        event_filter.from_criteria(raw)


def test_a_pattern_over_the_size_limit_is_refused() -> None:
    long = json.dumps({"body": {"A": ["x" * event_filter.MAX_PATTERN_CHARS]}})
    with pytest.raises(FilterError):
        event_filter.parse(long)


def test_a_pattern_nested_too_deeply_is_refused() -> None:
    node: Any = {"a": [1]}
    for _ in range(event_filter.MAX_DEPTH + 2):
        node = {"n": node}
    with pytest.raises(FilterError, match="nested deeper"):
        event_filter.parse(json.dumps(node))


def test_a_pattern_with_too_many_rules_is_refused() -> None:
    rules = [f"v{i}" for i in range(event_filter.MAX_RULES + 1)]
    with pytest.raises(FilterError, match="more than"):
        event_filter.parse(json.dumps({"a": rules}))


def test_a_deeply_nested_json_text_is_refused_not_crashed() -> None:
    with pytest.raises(FilterError):
        event_filter.parse("[" * 3000 + "]" * 3000)


def test_a_batch_is_split_by_the_filters_and_the_rest_are_dropped() -> None:
    class Row:
        source_arn = "arn:aws:sqs:us-east-1:000000000000:q"
        config = {"filters": [json.dumps({"body": {"Keep": [True]}})]}

    batch = [
        {"MessageId": "1", "ReceiptHandle": "r1", "Body": json.dumps({"Keep": True})},
        {"MessageId": "2", "ReceiptHandle": "r2", "Body": json.dumps({"Keep": False})},
    ]
    kept, dropped = _split_by_filters(Row(), batch, "us-east-1")  # type: ignore[arg-type]
    assert [m["MessageId"] for m in kept] == ["1"]
    assert [m["MessageId"] for m in dropped] == ["2"]


def test_a_batch_with_no_filters_is_not_split() -> None:
    class Row:
        source_arn = "arn:aws:sqs:us-east-1:000000000000:q"
        config: dict[str, Any] = {}

    batch = [{"MessageId": "1", "ReceiptHandle": "r1", "Body": "x"}]
    kept, dropped = _split_by_filters(Row(), batch, "us-east-1")  # type: ignore[arg-type]
    assert kept == batch
    assert dropped == []
