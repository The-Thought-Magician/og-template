"""The base of the monitor without the database: refusals, budgets, safe patterns, the metric and
alarm arithmetic, the gRPC tables and calls, and routing. No cloud is called, and the background
loop is not started; each step is called by the test."""

from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from typing import Any, cast

import grpc
import pytest
from google.protobuf import json_format

from app.cloud import monitor
from app.cloud.call import Refused, Request
from app.cloud.grpc import calls, messages
from app.cloud.grpc import start as grpc_start
from app.cloud.monitor import alarms, amazon, azure, budget, logs, metrics, oracle, patterns
from app.cloud.monitor.budget import Budget
from app.cloud.monitor.common import KINDS, Problem, Reply
from app.config import Settings

NOW = datetime(2027, 1, 1, 12, 0, tzinfo=UTC)
SETTINGS = cast(Settings, SimpleNamespace(cloud_push_local=False, cloud_topic_email=False))


def request(headers: dict[str, str] | None = None) -> Request:
    return Request("POST", "/x", "", headers or {}, b"{}", "req-1")


def test_problem_keeps_kind_and_message() -> None:
    problem = Problem("missing", "There is no such group.")
    assert (problem.kind, problem.message) == ("missing", "There is no such group.")


def test_problem_refuses_an_unknown_kind() -> None:
    with pytest.raises(ValueError):
        Problem("nope", "text")


def test_every_kind_has_a_name_in_each_part() -> None:
    for part in (amazon, azure, oracle, monitor.google):
        assert set(part.NAMES) == set(KINDS)


def test_a_reply_defaults_to_200_with_no_headers() -> None:
    reply = Reply(body={"a": 1})
    assert (reply.status, reply.headers) == (200, {})


# Patterns.


def test_pattern_plain_text_is_accepted() -> None:
    patterns.check("ERROR .* timeout")


@pytest.mark.parametrize("source", ["", "a" * (patterns.MAX_PATTERN + 1)])
def test_pattern_refuses_empty_and_too_long(source: str) -> None:
    with pytest.raises(Problem) as refused:
        patterns.check(source)
    assert refused.value.kind == "invalid"


def test_pattern_refuses_bad_syntax() -> None:
    with pytest.raises(Problem, match="not a valid"):
        patterns.check("(")


@pytest.mark.parametrize("source", [r"(a)\1", r"(?P<x>a)(?P=x)", "a(?=b)", "a(?<!b)"])
def test_pattern_refuses_backreferences_and_lookarounds(source: str) -> None:
    with pytest.raises(Problem, match="Backreferences"):
        patterns.check(source)


def test_pattern_refuses_groups_nested_too_deep() -> None:
    with pytest.raises(Problem, match="nests groups"):
        patterns.check("(" * (patterns.MAX_DEPTH + 1) + "a" + ")" * (patterns.MAX_DEPTH + 1))


def test_pattern_accepts_groups_nested_to_the_limit() -> None:
    patterns.check("(" * patterns.MAX_DEPTH + "a" + ")" * patterns.MAX_DEPTH)


def test_pattern_does_not_count_escaped_parentheses_as_groups() -> None:
    patterns.check(r"\(" * 20 + "a")


@pytest.mark.parametrize("source", ["(a+)+", "(a|a)*", "(x{2})?", "(a|b)+"])
def test_pattern_refuses_a_repeat_on_a_group_that_repeats_or_chooses(source: str) -> None:
    with pytest.raises(Problem, match="repeated group"):
        patterns.check(source)


def test_pattern_refuses_too_many_repeats() -> None:
    with pytest.raises(Problem, match="repeats"):
        patterns.check("a*" * (patterns.MAX_REPEATS + 1))


def test_pattern_allows_a_group_that_is_not_repeated() -> None:
    patterns.check("(a|b)c+")


async def test_matcher_reports_each_subject() -> None:
    async with patterns.Matcher(r"ERR\d+") as matcher:
        assert await matcher.matches(["ERR12 here", "fine"], Budget()) == [True, False]


async def test_matcher_is_stopped_when_its_time_runs_out() -> None:
    # Four unbounded repeats on 4 KB of text take far longer than the budget allows.
    subject = "a" * patterns.MAX_SUBJECT
    async with patterns.Matcher(".*.*.*.*x") as matcher:
        with pytest.raises(Problem) as refused:
            await matcher.matches([subject], Budget(seconds=0.3))
    assert refused.value.kind == "too_much"


async def test_matcher_refuses_when_the_budget_has_no_time_left() -> None:
    now = [0.0]
    async with patterns.Matcher("a") as matcher:
        clock_budget = Budget(seconds=1.0, clock=lambda: now[0])
        now[0] = 5.0
        with pytest.raises(Problem):
            await matcher.matches(["a"], clock_budget)


# Budgets and sizes.


def test_budget_refuses_more_rows_than_allowed() -> None:
    limit = Budget(rows=3)
    limit.read_rows(3)
    with pytest.raises(Problem) as refused:
        limit.read_rows(1)
    assert refused.value.kind == "too_much"


def test_budget_refuses_more_time_than_allowed() -> None:
    now = [0.0]
    clock_budget = Budget(seconds=2.0, clock=lambda: now[0])
    now[0] = 2.5
    with pytest.raises(Problem):
        clock_budget.read_rows(0)


def test_budget_refuses_more_size_than_allowed() -> None:
    kept = Budget(size=10)
    kept.keep(10)
    with pytest.raises(Problem):
        kept.keep(1)


def test_budget_left_never_drops_below_a_tenth_of_a_second() -> None:
    now = [0.0]
    clock_budget = Budget(seconds=1.0, clock=lambda: now[0])
    now[0] = 50.0
    assert clock_budget.left() == pytest.approx(0.1)


def test_budget_defaults_are_the_module_limits() -> None:
    assert budget.Budget().rows == budget.MAX_ROWS


def test_event_size_counts_bytes_not_characters() -> None:
    assert logs.Event(NOW, "é").size() == 2


# Metrics.


def test_percentile_is_nearest_rank() -> None:
    assert metrics.percentile(list(range(1, 11)), 90) == 9
    assert metrics.percentile([5.0], 100) == 5.0
    assert metrics.percentile([], 50) is None


@pytest.mark.parametrize("name", ["Sum", "Average", "Minimum", "Maximum", "SampleCount"])
def test_known_statistics_parse(name: str) -> None:
    assert metrics.parse_statistic(name) == metrics.Statistic(name)


def test_percentile_statistic_parses_its_number() -> None:
    assert metrics.parse_statistic("p99.9") == metrics.Statistic("percentile", 99.9)


@pytest.mark.parametrize("name", ["Median", "p101", "pabc", "p-1"])
def test_unknown_statistics_are_refused(name: str) -> None:
    with pytest.raises(Problem):
        metrics.parse_statistic(name)


def test_labels_hash_does_not_depend_on_order() -> None:
    assert metrics.labels_hash({"a": "1", "b": "2"}) == metrics.labels_hash({"b": "2", "a": "1"})
    assert metrics.labels_hash({"a": "1"}) != metrics.labels_hash({"a": "2"})


def test_bucket_start_rounds_down_to_the_period() -> None:
    at = datetime(2027, 1, 1, 12, 34, 56, tzinfo=UTC)
    assert metrics.bucket_start(at, 300) == datetime(2027, 1, 1, 12, 30, tzinfo=UTC)


def _point(second: int, value: float, values: tuple[float, ...] = ()) -> metrics.PointData:
    return metrics.PointData(NOW + timedelta(seconds=second), 1, value, value, value, values, 60)


def test_series_puts_points_in_their_slots_and_drops_the_rest() -> None:
    points = [_point(0, 1.0, (1.0,)), _point(30, 3.0, (3.0,)), _point(200, 9.0, (9.0,))]
    slots = metrics.series(points, 60, NOW, NOW + timedelta(seconds=180))
    assert len(slots) == 3
    assert slots[0] is not None and slots[0].count == 2
    assert slots[0].values == (1.0, 3.0)
    assert slots[1] is None and slots[2] is None


def test_series_keeps_values_only_when_every_point_has_them() -> None:
    points = [_point(0, 1.0, (1.0,)), _point(10, 5.0)]
    slots = metrics.series(points, 60, NOW, NOW + timedelta(seconds=60))
    assert slots[0] is not None and slots[0].values == ()


def test_value_of_reads_each_statistic() -> None:
    bucket = metrics.Bucket(NOW, 4, 10.0, 1.0, 4.0, (1.0, 2.0, 3.0, 4.0))
    assert metrics.value_of(bucket, metrics.Statistic("Sum")) == 10.0
    assert metrics.value_of(bucket, metrics.Statistic("Average")) == 2.5
    assert metrics.value_of(bucket, metrics.Statistic("Minimum")) == 1.0
    assert metrics.value_of(bucket, metrics.Statistic("Maximum")) == 4.0
    assert metrics.value_of(bucket, metrics.Statistic("SampleCount")) == 4.0
    assert metrics.value_of(bucket, metrics.Statistic("percentile", 50.0)) == 2.0


def test_value_of_is_none_for_an_empty_bucket_or_a_percentile_without_values() -> None:
    assert metrics.value_of(None, metrics.Statistic("Sum")) is None
    aggregate = metrics.Bucket(NOW, 2, 9.0, 1.0, 8.0, ())
    assert metrics.value_of(aggregate, metrics.Statistic("percentile", 50.0)) is None


# Alarms.


def _breach(value: float) -> bool:
    return value > 5


@pytest.mark.parametrize(
    ("window", "missing", "state"),
    [
        ([6.0, 7.0, 1.0], alarms.Missing.MISSING, alarms.State.ALARM),
        ([6.0, 1.0, 1.0], alarms.Missing.MISSING, alarms.State.OK),
        ([None, None], alarms.Missing.MISSING, alarms.State.INSUFFICIENT_DATA),
        ([None, None], alarms.Missing.BREACHING, alarms.State.ALARM),
        ([None, None], alarms.Missing.NOT_BREACHING, alarms.State.OK),
        ([None, 6.0], alarms.Missing.NOT_BREACHING, alarms.State.OK),
        ([None, 6.0], alarms.Missing.BREACHING, alarms.State.ALARM),
        ([None, 6.0], alarms.Missing.MISSING, alarms.State.OK),
    ],
)
def test_judge_applies_the_missing_rule(
    window: list[float | None], missing: alarms.Missing, state: alarms.State
) -> None:
    assert alarms.judge(window, _breach, need=2, missing=missing).state is state


def test_judge_keeps_the_state_when_ignoring_an_empty_window() -> None:
    judgement = alarms.judge([None], _breach, need=1, missing=alarms.Missing.IGNORE)
    assert judgement.state is None


def test_judge_counts_only_present_points_when_ignoring_missing_ones() -> None:
    judgement = alarms.judge([None, 9.0], _breach, need=1, missing=alarms.Missing.IGNORE)
    assert judgement.state is alarms.State.ALARM


def test_action_round_trips_through_json() -> None:
    action = alarms.Action("push", "https://example.com/hook")
    assert alarms.Action.from_json(action.as_json()) == action


def test_check_actions_accepts_a_topic_when_the_cloud_has_a_publisher() -> None:
    alarms.PUBLISHERS["check-cloud"] = _noop_publisher
    try:
        alarms.check_actions("check-cloud", [alarms.Action("topic", "orders")], SETTINGS)
    finally:
        del alarms.PUBLISHERS["check-cloud"]


async def _noop_publisher(
    session: Any, name: str, body: bytes, now: datetime, settings: Any
) -> None:
    return None


@pytest.mark.parametrize(
    "action",
    [
        alarms.Action("push", "http://example.com/hook"),
        alarms.Action("email", "owner@example.com"),
        alarms.Action("topic", "orders"),
        alarms.Action("lambda", "arn"),
    ],
)
def test_check_actions_refuses_what_this_server_cannot_send(action: alarms.Action) -> None:
    with pytest.raises(Problem) as refused:
        alarms.check_actions("no-such-cloud", [action], SETTINGS)
    assert refused.value.kind == "invalid"


def test_check_actions_refuses_email_when_email_is_off() -> None:
    with pytest.raises(Problem, match="CLOUD_TOPIC_EMAIL"):
        alarms.check_actions("amazon", [alarms.Action("email", "a@example.com")], SETTINGS)


def test_check_actions_accepts_email_when_email_is_on() -> None:
    on = cast(Settings, SimpleNamespace(cloud_push_local=False, cloud_topic_email=True))
    alarms.check_actions("amazon", [alarms.Action("email", "a@example.com")], on)


def test_change_body_names_the_alarm_and_the_states() -> None:
    judgement = alarms.Judgement(alarms.State.ALARM, "2 of 2 datapoints breach; 2 are needed.")
    body = alarms.change_body("amazon", "s1", "cpu", "OK", judgement, NOW)
    assert b'"previous_state": "OK"' in body
    assert b'"state": "ALARM"' in body
    assert b'"alarm": "cpu"' in body


# gRPC tables and calls.


def _classes() -> dict[str, Any]:
    return messages.build(
        "test.pkg",
        "test/pkg.proto",
        {
            "Thing": [
                ("name", 1, "string"),
                ("tags", 2, "repeated string"),
                ("labels", 3, "map string string"),
                ("kind", 4, "enum Kind"),
                ("at", 5, "message google.protobuf.Timestamp"),
                ("count", 6, "int64"),
                ("nested", 7, "map string message Thing"),
            ]
        },
        enums={"Kind": [("KIND_UNSPECIFIED", 0), ("GAUGE", 1)]},
    )


def test_a_table_builds_messages_that_convert_to_json_names() -> None:
    thing = _classes()["Thing"](name="x", tags=["a"], labels={"k": "v"}, kind=1, count=3)
    as_json = json_format.MessageToDict(thing)
    assert as_json["kind"] == "GAUGE"
    assert as_json["count"] == "3"
    assert as_json["labels"] == {"k": "v"}


def test_a_table_refuses_a_type_it_does_not_know() -> None:
    with pytest.raises(ValueError):
        messages.build("p", "f.proto", {"A": [("x", 1, "widget")]})


def test_a_table_refuses_a_field_type_it_cannot_read() -> None:
    with pytest.raises(ValueError):
        messages.build("p", "f.proto", {"A": [("x", 1, "message")]})


class _Context:
    def __init__(self, metadata: list[tuple[str, str]] | None = None) -> None:
        self.metadata = metadata or [("Authorization", "Bearer token")]
        self.aborted: tuple[grpc.StatusCode, str] | None = None

    def invocation_metadata(self) -> list[tuple[str, str]]:
        return self.metadata

    async def abort(self, code: grpc.StatusCode, details: str) -> None:
        self.aborted = (code, details)
        raise RuntimeError("aborted")


async def test_a_unary_call_is_the_json_door_call_and_its_reply() -> None:
    classes = _classes()
    seen: dict[str, Any] = {}

    async def invoke(path: str, metadata: Any, body: dict[str, Any]) -> dict[str, Any]:
        seen.update(path=path, metadata=dict(metadata), body=body)
        return {"name": "answer"}

    method = calls.Method("/test.Svc/Echo", classes["Thing"], classes["Thing"])
    reply = await calls._unary(method, invoke)(
        classes["Thing"](name="asked"), cast(grpc.aio.ServicerContext, _Context())
    )
    assert reply.name == "answer"
    assert seen["path"] == "/test.Svc/Echo"
    assert seen["metadata"]["authorization"] == "Bearer token"
    assert seen["body"] == {"name": "asked"}


async def test_a_refusal_ends_the_call_with_the_matching_status() -> None:
    classes = _classes()

    async def invoke(path: str, metadata: Any, body: dict[str, Any]) -> dict[str, Any]:
        raise Refused("Missing", "No such thing.", 404)

    context = _Context()
    method = calls.Method("/test.Svc/Echo", classes["Thing"], classes["Thing"])
    with pytest.raises(RuntimeError):
        await calls._unary(method, invoke)(
            classes["Thing"](), cast(grpc.aio.ServicerContext, context)
        )
    assert context.aborted == (grpc.StatusCode.NOT_FOUND, "No such thing.")


def test_a_status_is_unknown_for_an_http_status_with_no_match() -> None:
    assert calls.status_of(Refused("X", "m", 418)) is grpc.StatusCode.UNKNOWN
    assert calls.status_of(Refused("X", "m", 429)) is grpc.StatusCode.RESOURCE_EXHAUSTED


def test_service_names_each_method_by_its_short_name() -> None:
    classes = _classes()
    method = calls.Method("/test.Svc/Echo", classes["Thing"], classes["Thing"])

    async def invoke(path: str, metadata: Any, body: dict[str, Any]) -> dict[str, Any]:
        return {}

    handler = calls.service("test.Svc", [method], invoke)
    assert handler.service(_details("/test.Svc/Echo")) is not None


def _details(method: str) -> Any:
    return SimpleNamespace(method=method, invocation_metadata=())


async def test_grpc_does_not_start_when_its_port_is_zero() -> None:
    assert await grpc_start(0, []) is None


def test_grpc_constants_match_the_limits_in_the_docs() -> None:
    from app.cloud import grpc as cloud_grpc

    assert cloud_grpc.MAX_MESSAGE == 4 * 1024 * 1024
    assert cloud_grpc.MAX_CALLS == 100


# Routing and replies.


@pytest.mark.parametrize(
    ("raw_path", "headers", "claimed"),
    [
        ("/v2/entries:write", {}, True),
        ("/v3/projects/p/timeSeries", {}, True),
        ("/google.monitoring.v3.MetricService/CreateTimeSeries", {}, True),
        ("/v1/projects/p/secrets", {}, False),
        ("/20200831/logs/x/actions/push", {}, True),
        ("/20180608/secrets", {}, False),
        ("/subscriptions/s/resourceGroups/g/providers/Microsoft.Insights/metricAlerts/a", {}, True),
        ("/secrets", {}, False),
        ("/", {"x-amz-target": "Logs_20140328.PutLogEvents"}, True),
        ("/", {"x-amz-target": "GraniteServiceVersion20100801.PutMetricData"}, True),
        ("/", {"x-amz-target": "secretsmanager.GetSecretValue"}, False),
    ],
)
def test_claims_pick_the_monitor_calls_of_each_cloud(
    raw_path: str, headers: dict[str, str], claimed: bool
) -> None:
    assert monitor.claims(raw_path, "", headers) is claimed


def test_reply_of_a_dict_is_a_json_200() -> None:
    response = monitor._reply(oracle, {"ok": True}, request())
    assert response.status_code == 200
    assert response.body == b'{"ok": true}'


def test_reply_of_a_reply_keeps_its_status_and_bytes() -> None:
    response = monitor._reply(amazon, Reply(status=204, body=b"", headers={"x": "1"}), request())
    assert response.status_code == 204
    assert response.headers["x"] == "1"


def test_reply_with_no_body_is_empty() -> None:
    assert monitor._reply(azure, Reply(status=204), request()).body == b""


def test_refusal_takes_the_part_name_for_the_kind() -> None:
    refused = monitor.refusal(amazon, Problem("denied", "No."))
    assert (refused.code, refused.status) == ("AccessDeniedException", 403)


async def test_a_call_to_no_monitor_part_is_refused_as_not_found() -> None:
    with pytest.raises(Refused) as refused:
        await monitor.call_json(
            "/nothing",
            {},
            {},
            request_id="r",
            sessions=cast(alarms.Sessions, None),
            settings=cast(Settings, None),
        )
    assert refused.value.status == 404


def test_a_key_may_use_only_names_with_its_monitor_prefix() -> None:
    from app.cloud.auth import Caller

    limited = Caller("key", None, None, monitor_prefix="app-")
    assert limited.may_use_monitor("app-cpu")
    assert not limited.may_use_monitor("other-cpu")
    assert not Caller("key", None, None).may_use_monitor("app-cpu")
