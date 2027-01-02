"""Google's monitor without a database: names, times, page tokens, the filter language, MQL, the
route table and the gRPC tables. Nothing is called, and no cloud is reached."""

from datetime import UTC, datetime
from typing import Any

import pytest

from app.cloud.monitor import (
    google,
    google_filter,
    google_grpc,
    google_names,
    google_query,
    google_routes,
)
from app.cloud.monitor.budget import Budget
from app.cloud.monitor.common import Problem


def test_parent_and_log_names() -> None:
    assert google_names.parent_of("projects/P/logs/app%2Fweb") == "projects/P"
    assert google_names.log_id_of("projects/P/logs/app%2Fweb") == ("projects/P", "app/web")
    assert google_names.log_name("projects/P", "app/web") == "projects/P/logs/app%2Fweb"
    with pytest.raises(Problem):
        google_names.parent_of("things/P")
    with pytest.raises(Problem):
        google_names.parent_of("projects/" + "x" * 1001)
    with pytest.raises(Problem):
        google_names.log_id_of("projects/P/sinks/s")
    with pytest.raises(Problem):
        google_names.log_id_of("projects/P/logs/")


def test_split_names_and_topics() -> None:
    assert google_names.split_name("projects/P/sinks/s1", "sinks") == ("projects/P", "s1")
    assert google_names.split_topic("projects/P/topics/T") == ("P", "T")
    with pytest.raises(Problem):
        google_names.split_name("projects/P/sinks/", "sinks")
    with pytest.raises(Problem):
        google_names.split_name("projects/P/topics/T", "sinks")


def test_times_and_page_sizes() -> None:
    assert google_names.rfc3339(datetime(2027, 1, 1, tzinfo=UTC)) == "2027-01-01T00:00:00.000000Z"
    assert google_names.moment("2027-01-01T00:00:00.123456789Z") == datetime(
        2027, 1, 1, 0, 0, 0, 123456, tzinfo=UTC
    )
    assert google_names.moment("2027-01-01T00:00:00").tzinfo is UTC
    with pytest.raises(Problem):
        google_names.moment("yesterday")
    assert google_names.page_size(None) == 50
    assert google_names.page_size("0") == 50
    assert google_names.page_size("5000") == 1000
    with pytest.raises(Problem):
        google_names.page_size("-1")
    with pytest.raises(Problem):
        google_names.page_size("many")


def test_page_tokens_and_flags() -> None:
    token = google_names.seal({"t": "2027-01-01T00:00:00.000000Z", "i": 3})
    assert google_names.unseal(token) == {"t": "2027-01-01T00:00:00.000000Z", "i": 3}
    assert google_names.unseal("") == {}
    with pytest.raises(Problem):
        google_names.unseal("!!!")
    assert google_names.flag(None) is False
    with pytest.raises(Problem):
        google_names.flag("yes")
    assert google_names.mask_of("") is None
    assert google_names.mask_of("a, b") == ["a", "b"]
    with pytest.raises(Problem):
        google_names.mask_of(",")


async def test_filter_restrictions_and_boolean_parts() -> None:
    tree = google_filter.parse('resource.type="gce_instance" AND severity>=ERROR')
    rows = [
        {"resource": {"type": "gce_instance"}, "severity": "ERROR"},
        {"resource": {"type": "gce_instance"}, "severity": "INFO"},
        {"resource": {"type": "k8s"}, "severity": "CRITICAL"},
    ]
    assert await google_filter.evaluate(tree, rows, Budget()) == [True, False, False]


async def test_filter_has_global_and_negation() -> None:
    rows = [{"textPayload": "disk error"}, {"textPayload": "ok"}]
    assert await google_filter.evaluate(google_filter.parse("error"), rows, Budget()) == [
        True,
        False,
    ]
    assert await google_filter.evaluate(google_filter.parse("-error"), rows, Budget()) == [
        False,
        True,
    ]
    assert await google_filter.evaluate(
        google_filter.parse("NOT textPayload:ok"), rows, Budget()
    ) == [True, False]
    assert await google_filter.evaluate(google_filter.parse("textPayload:*"), rows, Budget()) == [
        True,
        True,
    ]


async def test_filter_or_and_parentheses() -> None:
    rows = [{"a": "1", "b": "2"}, {"a": "1", "b": "9"}, {"a": "0", "b": "2"}]
    tree = google_filter.parse("(a=1 OR a=0) AND b=2")
    assert await google_filter.evaluate(tree, rows, Budget()) == [True, False, True]


async def test_filter_times_and_empty() -> None:
    rows = [{"timestamp": "2027-01-01T00:00:00Z"}, {"timestamp": "2026-12-31T00:00:00Z"}]
    tree = google_filter.parse('timestamp >= "2027-01-01T00:00:00Z"')
    assert await google_filter.evaluate(tree, rows, Budget()) == [True, False]
    assert google_filter.parse("") is None
    assert await google_filter.evaluate(None, rows, Budget()) == [True, True]


def test_filter_refusals() -> None:
    for text in ("a AND", "(a", "a=", "a b) c"):
        with pytest.raises(Problem):
            google_filter.parse(text)
    with pytest.raises(Problem):
        google_filter.parse("(" * 25 + "a" + ")" * 25)
    with pytest.raises(Problem):
        google_filter.parse("a" * (google_filter.MAX_LENGTH + 1))


def test_mql_parse_and_refusals() -> None:
    query = google_query.parse(
        "fetch gce_instance :: compute.googleapis.com/instance/cpu/utilization"
        ' | filter metric.label.zone == "a" && resource.label.project_id != "p"'
        " | within 2h | every 60s | group_by [resource.label.instance_id], mean"
    )
    assert query.resource == "gce_instance"
    assert query.within == 7200 and query.every == 60
    assert query.group_by == ("resource.labels.instance_id",)
    assert query.conditions == (
        ("metric.labels.zone", "=", "a"),
        ("resource.labels.project_id", "!=", "p"),
    )
    for text in (
        "nonsense",
        "fetch a :: b | join c",
        "fetch a :: b | within 3 years",
        "fetch a :: b | group_by [x], mean",
    ):
        with pytest.raises(Problem):
            google_query.parse(text)


def test_routes_and_gateway_forms() -> None:
    assert google.matches("/v2/projects/P/sinks", "", {})
    assert google.matches("/v3/projects/P/timeSeries", "", {})
    assert google.matches("/google.monitoring.v3.MetricService/CreateTimeSeries", "", {})
    assert not google.matches("/v1/projects/P/topics/T", "", {})
    found = google_routes.ROUTES
    assert any(
        route.method == "DELETE" and route.pattern.match("/v2/projects/P/logs/app%2Fweb")
        for route in found
    )
    verb, path, query, body = google_grpc.rest_form(
        "/google.monitoring.v3.MetricService/ListTimeSeries",
        {
            "name": "projects/P",
            "filter": 'metric.type = "x"',
            "interval": {"startTime": "2027-01-01T00:00:00Z"},
        },
    )
    assert (verb, path) == ("GET", "/v3/projects/P/timeSeries")
    assert query["interval.startTime"] == ["2027-01-01T00:00:00Z"]
    assert body == {}
    assert google_grpc.rest_form("/google.unknown/Method", {"a": 1})[1] == "/google.unknown/Method"


async def _unused(path: str, headers: Any, body: Any) -> dict[str, Any]:
    raise AssertionError("not called at build time")


def test_grpc_services_are_built() -> None:
    handlers = google_grpc.services(_unused)
    assert len(handlers) == len(google_grpc.MONITOR_METHODS) + len(google_grpc.LOGGING_METHODS)
