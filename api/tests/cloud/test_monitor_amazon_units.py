"""Amazon's monitor without the database: filter patterns, Logs Insights parsing, the operation
tables and their checks, the event-stream frames, and the composite alarm rule. No cloud is called.
"""

import struct
import zlib

import pytest

from app.cloud.monitor import (
    amazon,
    amazon_alarms,
    amazon_filter,
    amazon_insights,
    amazon_live,
    amazon_ops,
    amazon_rules,
)
from app.cloud.monitor.alarms import State
from app.cloud.monitor.common import Problem


@pytest.mark.parametrize(
    ("pattern", "message", "expected"),
    [
        ("ERROR", "an ERROR here", True),
        ('"two words"', "two words", True),
        ("ERROR -DEBUG", "ERROR DEBUG", False),
        ("?WARN ?INFO", "INFO line", True),
        ("ERROR ?WARN ?INFO", "ERROR", False),
        ("{ $.status = 500 }", '{"status": 500}', True),
        ("{ $.status = 500 }", "not json", False),
        ('{ $.path = "/api/*" }', '{"path": "/api/items"}', True),
        ("{ $.n > 3 && $.ok = true }", '{"n": 4, "ok": true}', True),
        ('{ $.n > 3 || $.m = "x" }', '{"n": 1, "m": "y"}', False),
        ('{ $.a.b = "x" }', '{"a": {"b": "x"}}', True),
        ("{ $.list[1] = 2 }", '{"list": [1, 2]}', True),
        ("[ip, user, status = 500]", "1.2.3.4 bob 500", True),
        ("[ip, user, status = 500]", "1.2.3.4 bob 404", False),
        ('[..., last = "end"]', "a b end", True),
        ("[first, ...]", "a b c", True),
    ],
)
def test_filter_patterns_match(pattern: str, message: str, expected: bool) -> None:
    assert amazon_filter.compile_pattern(pattern)(message) is expected


@pytest.mark.parametrize(
    "pattern",
    [
        "x" * 1025,
        '"not closed',
        "{ $.a = 1 ",
        "{ ($.a = 1) }",
        "{ a = 1 }",
        "[a, b",
        "[a, ..., b, ...]",
        "[a, ..., b]",
        '{ $.a "x" }',
    ],
)
def test_filter_patterns_refuse(pattern: str) -> None:
    with pytest.raises(Problem) as refused:
        amazon_filter.compile_pattern(pattern)
    assert refused.value.kind == "invalid"


def test_empty_filter_pattern_matches_everything() -> None:
    assert amazon_filter.compile_pattern("")("anything") is True


def test_insights_parses_each_command() -> None:
    query = amazon_insights.parse(
        'fields @timestamp, @message | filter status = 500 and (host like "web" or not x < 2) '
        "| stats count(*) as n, avg(bytes) by host | sort n desc | limit 5"
    )
    assert query.fields == ["@timestamp", "@message"]
    assert query.stats[0] == ("count", None, "n")
    assert query.by == ["host"]
    assert query.sort == ("n", False)
    assert query.limit == 5


@pytest.mark.parametrize(
    "text",
    [
        "",
        "parse @message",
        "filter a =",
        "filter (a = 1",
        "filter a like 5",
        "stats sum(*)",
        "stats median(x)",
        "stats count(*) by",
        "limit 0",
        "sort a b c",
        "filter a = 1 extra",
        "filter a = 1 | filter b = 2 " * 30,
    ],
)
def test_insights_refuses_what_it_cannot_read(text: str) -> None:
    with pytest.raises(Problem):
        amazon_insights.parse(text)


def test_insights_refuses_a_malformed_query_with_its_own_class() -> None:
    with pytest.raises(amazon_insights.Malformed):
        amazon_insights.parse("parse @message")


def test_every_logs_operation_has_a_handler() -> None:
    assert set(amazon_ops.LOGS) <= set(amazon.HANDLERS["logs"])


def test_every_cloudwatch_operation_has_a_handler() -> None:
    assert set(amazon_ops.METRICS) <= set(amazon.HANDLERS["monitoring"])


def test_a_required_member_is_checked() -> None:
    spec = amazon_ops.LOGS["CreateLogGroup"]
    with pytest.raises(Problem):
        amazon_ops.check(spec, {})


@pytest.mark.parametrize(
    ("service", "name", "body"),
    [
        ("logs", "CreateLogGroup", {"logGroupName": "bad name!"}),
        ("logs", "CreateLogGroup", {"logGroupName": "ok", "logGroupClass": "NOPE"}),
        ("logs", "PutRetentionPolicy", {"logGroupName": "g", "retentionInDays": "7"}),
        ("logs", "CreateLogStream", {"logGroupName": "g", "logStreamName": "a:b"}),
        (
            "monitoring",
            "SetAlarmState",
            {"AlarmName": "a", "StateValue": "RED", "StateReason": "x"},
        ),
        ("monitoring", "PutMetricAlarm", {"AlarmName": "a", "Period": "60"}),
    ],
)
def test_a_listed_member_is_checked(service: str, name: str, body: dict) -> None:
    spec = (amazon_ops.LOGS if service == "logs" else amazon_ops.METRICS)[name]
    with pytest.raises(Problem):
        amazon_ops.check(spec, body)


def test_an_unlisted_member_is_ignored() -> None:
    spec = amazon_ops.LOGS["CreateLogGroup"]
    amazon_ops.check(spec, {"logGroupName": "ok", "somethingNew": [1, 2]})


def test_frame_has_correct_lengths_and_checksums() -> None:
    message = amazon_live.frame({":event-type": "sessionUpdate"}, b"payload")
    total, headers = struct.unpack(">II", message[:8])
    assert total == len(message)
    assert headers > 0
    assert struct.unpack(">I", message[8:12])[0] == zlib.crc32(message[:8])
    assert struct.unpack(">I", message[-4:])[0] == zlib.crc32(message[:-4])
    assert message.endswith(b"payload" + struct.pack(">I", zlib.crc32(message[:-4])))


def test_composite_rule_reads_and_evaluates() -> None:
    tree, refs = amazon_rules.parse_rule('ALARM("a") AND NOT (OK("b") OR TRUE)')
    assert refs == ["a", "b"]
    assert amazon_rules.truth(tree, {"a": "ALARM", "b": "ALARM"}) is False
    assert amazon_rules.truth(tree, {"a": "ALARM", "b": "INSUFFICIENT_DATA"}) is False


def test_composite_rule_refuses_a_bad_rule() -> None:
    with pytest.raises(Problem):
        amazon_rules.parse_rule("ALARM(a)")
    with pytest.raises(Problem):
        amazon_rules.parse_rule('ALARM("a") AND')


def test_a_state_name_is_the_base_state() -> None:
    assert amazon_alarms.STATE_NAMES["ALARM"] is State.ALARM


def test_logs_errors_and_cloudwatch_errors_have_their_names() -> None:
    assert amazon.NAMES_LOGS["missing"] == ("ResourceNotFoundException", 400)
    assert amazon.NAMES_METRICS["missing"] == ("ResourceNotFound", 404)


def test_retention_rules_keep_points_as_the_cloud_does() -> None:
    by_period = {rule.period_below: rule for rule in amazon.RETENTION}
    assert by_period[60].keep.total_seconds() == 3 * 3600
    assert by_period[300].keep.days == 15
    assert by_period[3600].coarsen_to == 300
    assert by_period[86400].coarsen_to == 3600
