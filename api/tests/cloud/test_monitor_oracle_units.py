"""Oracle's monitor without a database: the Logging and Monitoring query languages, times and
durations, the metric checks, the route table and the alarm helpers. Nothing is called, and no cloud
is reached."""

from datetime import UTC, datetime, timedelta

import pytest

from app.cloud.call import Refused
from app.cloud.monitor import (
    oracle,
    oracle_alarms,
    oracle_base,
    oracle_lql,
    oracle_lql_eval,
    oracle_metrics,
    oracle_mql,
    oracle_mql_eval,
    oracle_routes,
)
from app.cloud.monitor.alarms import State
from app.cloud.monitor.budget import Budget
from app.cloud.monitor.common import Problem

NOW = datetime(2027, 1, 1, 12, 0, tzinfo=UTC)
COMPARTMENT = "ocid1.compartment.oc1..c"


def test_lql_reads_the_pipeline() -> None:
    query = oracle_lql.parse(
        f"search \"{COMPARTMENT}/g\" | where logContent = '*ERROR*' | top 2 by datetime"
        " | summarize count() as n by source as s"
    )
    assert query.streams == (f"{COMPARTMENT}/g",)
    assert [op[0] for op in query.ops] == ["where", "top", "summarize"]


@pytest.mark.parametrize(
    "text",
    [
        "",
        "where x = 1",
        'search "a" | $p',
        "search a",
        'search "a" | summarize sum() as x',
        'search "a" | top x by y',
        'search "a" | extend x',
        'search "a" | where x = 3x',
        'search "a" | where x =',
        'search "a" |',
        'search "a" | where x = 1 extra',
        'search "a" | where ' + "(" * 45 + "x = 1" + ")" * 45,
    ],
)
def test_lql_refuses_what_it_does_not_know(text: str) -> None:
    with pytest.raises(Problem):
        oracle_lql.parse(text)


def test_lql_filters_and_sorts_rows() -> None:
    rows = [
        {"logContent": "ERROR a", "n": 2, "id": "1"},
        {"logContent": "INFO b", "n": 5, "id": "2"},
        {"logContent": "ERROR c", "n": 7, "id": "3"},
    ]
    query = oracle_lql.parse(
        "search \"x\" | where logContent = '*ERROR*' | sort by n desc | select id, n"
    )
    out = oracle_lql_eval.run(query.ops, rows, Budget())
    assert out == [{"id": "3", "n": 7}, {"id": "1", "n": 2}]


def test_lql_summarizes_and_rounds_times() -> None:
    rows = [
        {"datetime": "2027-01-01T00:00:30.000Z", "n": 2},
        {"datetime": "2027-01-01T00:00:40.000Z", "n": 5},
    ]
    total = oracle_lql.parse('search "x" | summarize sum(n) as total')
    assert oracle_lql_eval.run(total.ops, rows, Budget()) == [{"total": 7}]
    counted = oracle_lql.parse('search "x" | count')
    assert oracle_lql_eval.run(counted.ops, rows, Budget()) == [{"count": 2}]
    bucket = oracle_lql.parse(
        "search \"x\" | extend rounddown(datetime, '1m') as bucket | dedup bucket"
    )
    assert oracle_lql_eval.run(bucket.ops, rows, Budget()) == [
        {"datetime": "2027-01-01T00:00:30.000Z", "n": 2, "bucket": "2027-01-01T00:00:00.000Z"}
    ]


def test_lql_refuses_more_kept_bytes_than_its_budget() -> None:
    rows = [{"n": index} for index in range(3)]
    query = oracle_lql.parse("search \"x\" | extend 'a long text that is kept' as note")
    with pytest.raises(Problem):
        oracle_lql_eval.run(query.ops, rows, Budget(size=5))


def test_lql_unknown_function_is_refused_when_run() -> None:
    query = oracle_lql.parse('search "x" | extend nosuch(n) as y')
    with pytest.raises(Problem):
        oracle_lql_eval.run(query.ops, [{"n": 1}], Budget())


def test_mql_reads_a_single_query() -> None:
    node = oracle_mql.parse(
        'CpuUtilization[1m]{resourceId = "a", name =~ "x|y*"}'
        ".groupBy(resourceId).percentile(0.99) > 2"
    )
    assert isinstance(node, oracle_mql.Single)
    assert node.interval == 60
    assert node.group_by == ("resourceId",)
    assert node.stat == oracle_mql.Stat("percentile", 0.99)
    assert node.predicate == oracle_mql.Predicate(">", (2,))
    assert node.filters[1] == oracle_mql.Filter("name", False, "x|y*")


def test_mql_joins_with_and_binding_tighter() -> None:
    node = oracle_mql.parse("A[1m].mean() > 1 && B[1m].mean() > 2 || C[1m].sum() == 3")
    assert isinstance(node, oracle_mql.Join) and node.op == "||"
    assert isinstance(node.left, oracle_mql.Join) and node.left.op == "&&"


@pytest.mark.parametrize(
    "text",
    [
        "",
        "A.mean() > 1",
        "A[90m].mean() > 1",
        "A[1m].median() > 1",
        "A[1m].percentile(2) > 1",
        "A[1m].absent(1s)",
        "A[1m].mean() ~ 1",
        "A[1m].mean() in 1",
        'A[1m].mean() > "x"',
        "A[1m]{x = 1}.mean()",
        "A[1m].mean() > 1 extra",
    ],
)
def test_mql_refuses_what_it_does_not_know(text: str) -> None:
    with pytest.raises(Problem):
        oracle_mql.parse(text)


def test_mql_predicates_and_flags() -> None:
    assert oracle_mql_eval.holds(3.0, oracle_mql.Predicate(">", (2,)))
    assert oracle_mql_eval.holds(1.0, oracle_mql.Predicate("in", (1, 2)))
    assert not oracle_mql_eval.holds(1.0, oracle_mql.Predicate("notin", (1, 2)))
    assert oracle_mql_eval.holds(1.0, oracle_mql.Predicate("=~", (1,)))
    assert oracle_mql_eval.flag_of(None, oracle_mql.Predicate("absent")) is True
    assert oracle_mql_eval.flag_of(None, oracle_mql.Predicate(">", (1,))) is None
    assert oracle_mql_eval.flag_of(None, None) is None
    assert oracle_mql_eval.flag_of(4.0, None) is True
    assert oracle_mql_eval._increment([1.0, 3.0, 2.0, 5.0]) == 5.0
    assert oracle_mql_eval._increment([]) is None
    assert oracle_mql_eval.resource_group_of(f"{COMPARTMENT}/rg") == "rg"
    assert oracle_mql_eval.resource_group_of(COMPARTMENT) is None


def test_times_and_durations() -> None:
    assert oracle_base.moment("2027-01-01T00:00:00Z", "t") == datetime(2027, 1, 1, tzinfo=UTC)
    assert oracle_base.duration("PT5M", "p") == 300
    assert oracle_base.duration("P1DT2H", "p") == 93600
    for bad in ("5M", "P", "PT", "PT0S", "P1X"):
        with pytest.raises(Problem):
            oracle_base.duration(bad, "p")
    with pytest.raises(Problem):
        oracle_base.moment("2027-01-01T00:00:00", "t")
    with pytest.raises(Problem):
        oracle_base.moment("not a time", "t")


def test_retention_steps() -> None:
    assert oracle_base.retention_days(30) == 30
    assert oracle_base.retention_days(None) is None
    for bad in (45, 210, 0):
        with pytest.raises(Problem):
            oracle_base.retention_days(bad)


def test_metric_checks() -> None:
    with pytest.raises(Problem):
        oracle_metrics._dimensions({})
    with pytest.raises(Problem):
        oracle_metrics._dimensions({"a b": "x"})
    with pytest.raises(Problem):
        oracle_metrics._dimensions({"a": ""})
    with pytest.raises(Problem):
        oracle_metrics._metadata({"k": "v" * 300})
    with pytest.raises(Problem):
        oracle_metrics._point(
            {"timestamp": "2027-01-01T00:00:00Z", "value": 1}, NOW + timedelta(hours=3)
        )
    with pytest.raises(Problem):
        oracle_metrics._point({"timestamp": "2027-01-01T00:00:00Z", "value": True}, NOW)
    with pytest.raises(Problem):
        oracle_metrics._point({"timestamp": "2027-01-01T11:59:00Z", "value": 1, "count": 0}, NOW)
    point = oracle_metrics._point(
        {"timestamp": "2027-01-01T11:59:00Z", "value": 2.0, "count": 3}, NOW
    )
    assert (point.count, point.total, point.values) == (3, 6.0, ())
    assert oracle_metrics.max_range(60) == timedelta(days=7)
    assert oracle_metrics.max_range(300) == timedelta(days=30)
    assert oracle_metrics.max_range(3600) == timedelta(days=90)


def test_routes_and_prefixes() -> None:
    assert oracle.matches("/20180401/alarms", "", {})
    assert not oracle.matches("/20210201/queues", "", {})
    alarms_get = [route for route in oracle_routes.ROUTES if route.method == "GET"]
    status = next(
        route for route in alarms_get if route.pattern.fullmatch("/20180401/alarms/status")
    )
    assert status.handler is oracle_alarms.status_list
    item = next(
        route
        for route in alarms_get
        if route.pattern.fullmatch("/20180401/alarms/ocid1.alarm.oc1..x")
    )
    assert item.handler is oracle_alarms.get_alarm
    with pytest.raises(Refused):
        oracle_routes._query("a=1&a=2")
    assert oracle_routes._query("a=1&b=") == {"a": "1", "b": ""}


def test_alarm_helpers() -> None:
    assert oracle_alarms.status_of(State.ALARM) == "FIRING"
    assert oracle_alarms.status_of(State.INSUFFICIENT_DATA) == "OK"
    assert oracle_alarms._window_of({"pendingDuration": "PT5M"}) == 5
    assert oracle_alarms._window_of({}) == 1
    with pytest.raises(Problem):
        oracle_alarms._severity("LOUD")
    with pytest.raises(Problem):
        oracle_alarms._query_ok("A[1m].mean()")
    with pytest.raises(Problem):
        oracle_alarms._query_ok("A[2m].mean() > 1")
    oracle_alarms._query_ok("A[1m].mean() > 1")
    window = {
        "timeSuppressFrom": "2027-01-01T11:00:00.000Z",
        "timeSuppressUntil": "2027-01-01T13:00:00.000Z",
    }
    assert oracle_alarms._suppressed({"suppression": window}, NOW)
    assert not oracle_alarms._suppressed({"suppression": window}, NOW + timedelta(hours=2))
    assert not oracle_alarms._suppressed({}, NOW)
    with pytest.raises(Problem):
        oracle_alarms._suppression(
            {
                "timeSuppressFrom": "2027-01-01T13:00:00Z",
                "timeSuppressUntil": "2027-01-01T12:00:00Z",
            }
        )
