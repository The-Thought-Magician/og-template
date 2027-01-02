"""Azure's monitor without a database: times and timespans, the KQL parser and evaluator, the route
table, the rule and group checks, the metric reads and pushes, the ingestion reads, and the alarm
rules. Nothing is called, and no cloud is reached."""

import gzip
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest

from app.cloud.auth import Caller
from app.cloud.call import Refused, Request
from app.cloud.monitor import (
    azure,
    azure_alarms,
    azure_alerts,
    azure_auth,
    azure_common,
    azure_groups,
    azure_ingest,
    azure_kql,
    azure_kql_eval,
    azure_metrics,
    azure_routes,
    azure_time,
)
from app.cloud.monitor.alarms import Action
from app.cloud.monitor.azure_common import (
    NAMES,
    arm_id,
    arm_key,
    error_body,
    first,
    json_body,
    list_of,
    text_of,
)
from app.cloud.monitor.budget import Budget
from app.cloud.monitor.common import KINDS, Problem

NOW = datetime(2027, 1, 1, 12, 0, tzinfo=UTC)


def problem_kind(action: Any) -> str:
    """The kind of the Problem an action raises, and fails the test when nothing is raised."""
    with pytest.raises(Problem) as raised:
        action()
    return raised.value.kind


# Times and timespans.


def test_durations_are_read_in_whole_seconds() -> None:
    assert azure_time.seconds_of("PT5M") == 300
    assert azure_time.seconds_of("P1D") == 86_400
    assert azure_time.seconds_of("PT1H30M") == 5_400
    assert azure_time.seconds_of("PT45S") == 45
    # The official Python client writes a timedelta this way.
    assert azure_time.seconds_of("PT3600.0S") == 3_600
    assert azure_time.seconds_of("PT0.5S") == 1
    assert problem_kind(lambda: azure_time.seconds_of("P")) == "invalid"
    assert problem_kind(lambda: azure_time.seconds_of("PT")) == "invalid"
    assert problem_kind(lambda: azure_time.seconds_of("PT0S")) == "invalid"
    assert problem_kind(lambda: azure_time.seconds_of("five minutes")) == "invalid"
    assert problem_kind(lambda: azure_time.seconds_of(None)) == "invalid"


def test_times_take_a_zone_and_a_bad_one_is_refused() -> None:
    assert azure_time.moment("2027-01-01T12:00:00Z") == NOW
    assert azure_time.moment("2027-01-01T12:00:00").tzinfo is UTC
    assert problem_kind(lambda: azure_time.moment("yesterday")) == "invalid"
    assert problem_kind(lambda: azure_time.moment(12)) == "invalid"


def test_timespans_take_a_duration_or_a_pair() -> None:
    assert azure_time.span_of("PT1H", NOW) == (NOW - timedelta(hours=1), NOW)
    start, end = azure_time.span_of("2027-01-01T10:00:00Z/2027-01-01T11:00:00Z", NOW)
    assert (start, end) == (
        datetime(2027, 1, 1, 10, tzinfo=UTC),
        datetime(2027, 1, 1, 11, tzinfo=UTC),
    )
    assert azure_time.span_of("PT1H/2027-01-01T11:00:00Z", NOW)[0] == datetime(
        2027, 1, 1, 10, tzinfo=UTC
    )
    assert azure_time.span_of("2027-01-01T10:00:00Z/PT2H", NOW)[1] == datetime(
        2027, 1, 1, 12, tzinfo=UTC
    )
    assert (
        problem_kind(lambda: azure_time.span_of("2027-01-01T11:00:00Z/2027-01-01T10:00:00Z", NOW))
        == "invalid"
    )


def test_stamps_and_durations_are_written_as_azure_writes_them() -> None:
    assert azure_time.stamp(NOW) == "2027-01-01T12:00:00Z"
    assert azure_time.duration_text(60) == "PT60S"


# The query language: parsing.


def test_a_query_parses_into_its_table_and_operators() -> None:
    query = azure_kql.parse(
        "MyTable_CL | where Level == 'error' and Count > 2 | project TimeGenerated, Level | take 5"
    )
    assert query.table == "MyTable_CL"
    assert [op[0] for op in query.ops] == ["where", "project", "take"]
    assert query.ops[2] == ("take", 5)
    assert query.ops[1] == ("project", ("TimeGenerated", "Level"))


def test_the_other_operators_parse() -> None:
    query = azure_kql.parse("T | top 3 by Name desc | sort by Size asc, Name | count;")
    assert query.ops[0][0] == "top" and query.ops[0][1] == 3
    assert query.ops[0][2] == ((("col", "Name"), True),)
    assert query.ops[1][0] == "sort"
    assert query.ops[2] == ("count",)


def test_expressions_parse_the_text_and_list_operators() -> None:
    query = azure_kql.parse(
        "T | where A has 'x' and B !has 'y' or C in (1, 2) or D !in ('p') or E between (1 .. 9)"
        " or F matches regex 'a+' or G contains_cs \"k\" or not(H) or ago(1h) < now()"
    )
    assert query.ops[0][0] == "where"


@pytest.mark.parametrize(
    "text",
    [
        "let x = 1; T",
        "set query_datascope = x; T",
        ".show tables",
        "T | extend X = 1",
        "T | summarize count() by Level",
        "T | union U",
        "T | where",
        "T | take many",
        "T | take 600000",
        "T | take 1.5",
        "T | project A = B",
        "T | where A == 'unclosed",
        "T | where A $ 2",
        "T | top 3 Name",
        "T | where A matches regex 5",
        "T | where A between 1",
        "",
        "   ",
        "T T",
        "T | where A like 'x'",
        "T | where (A == 1",
        "T | where A == ",
        "1 | take 2",
    ],
)
def test_queries_this_server_does_not_run_are_refused(text: str) -> None:
    assert problem_kind(lambda: azure_kql.parse(text)) == "invalid"


def test_a_bracketed_table_and_column_name_parse() -> None:
    query = azure_kql.parse("['My Table'] | project ['Col Name']")
    assert query.table == "My Table"
    assert query.ops[0] == ("project", ("Col Name",))


def test_comments_and_a_trailing_semicolon_are_allowed() -> None:
    assert azure_kql.parse("T // a comment\n| take 1;").ops == (("take", 1),)


def test_match_nodes_finds_regular_expressions_at_any_depth() -> None:
    query = azure_kql.parse(
        "T | where (A matches regex 'x') and not(B matches regex 'y') or C in (1, 2)"
    )
    found = azure_kql.match_nodes(query.ops[0][1])
    assert sorted(node[2] for node in found) == ["x", "y"]
    assert azure_kql.expressions_of(query) == [query.ops[0][1]]


def test_expressions_of_lists_only_the_where_keys() -> None:
    query = azure_kql.parse("T | top 2 by A desc | sort by B")
    assert azure_kql.expressions_of(query) == []


def test_a_regular_expression_in_a_sort_is_refused_when_the_query_runs() -> None:
    query = azure_kql.parse("T | sort by A matches regex 'x'")
    env = azure_kql_eval.Env(now=NOW)
    assert (
        problem_kind(lambda: azure_kql_eval._sorted([{"A": "x"}], query.ops[0][1], env))
        == "invalid"
    )


def test_a_query_nested_too_deep_or_too_long_is_refused() -> None:
    deep = "T | where " + "(" * 100 + "1" + ")" * 100
    assert problem_kind(lambda: azure_kql.parse(deep)) == "invalid"
    assert (
        problem_kind(lambda: azure_kql.parse("T | where A == '" + "x" * 17_000 + "'")) == "invalid"
    )
    assert problem_kind(lambda: azure_kql.parse("T | take " + "9" * 40)) == "invalid"


# The query language: evaluation.


def test_comparisons_and_text_words_follow_kusto_rules() -> None:
    row = {"Level": "Error happened", "Size": 7, "Name": "Alpha", "Empty": None}
    env = azure_kql_eval.Env(now=NOW)

    def truth(text: str) -> bool:
        node = azure_kql.parse(f"T | where {text}").ops[0][1]
        return azure_kql_eval.value(node, row, env, 0) is True

    assert truth("Size > 3 and Size <= 7")
    assert truth("Name =~ 'alpha'")
    assert truth("Name !~ 'beta'")
    assert truth("Level has 'error'")
    assert not truth("Level has 'err'")
    assert truth("Level contains 'ROR'")
    assert truth("Level startswith 'error'")
    assert truth("Level endswith 'PENED'")
    assert truth("Level has_cs 'Error'")
    assert not truth("Level contains_cs 'ERROR'")
    assert truth("Size in (1, 7)")
    assert truth("Size !in (1, 2)")
    assert truth("Size between (5 .. 9)")
    assert truth("not(Size == 1)")
    assert truth("isnull(Empty) and isempty(Empty) and isnotnull(Size)")
    assert not truth("Empty == 1")  # a null comparison is not true
    assert truth("Size + 1 == 8 and Size * 2 == 14 and Size / 2 == 3.5 and Size - 7 == 0")
    assert truth("iff(Size > 1, true, false)")
    assert truth("strlen(Name) == 5 and tolower(Name) == 'alpha' and toupper(Name) == 'ALPHA'")
    assert truth("toint('12') == 12 and toreal(1) == 1.0 and tostring(Size) == '7'")
    assert truth("coalesce(Empty, Size) == 7")


def test_time_functions_use_the_query_time() -> None:
    env = azure_kql_eval.Env(now=NOW)
    node = azure_kql.parse(
        "T | where TimeGenerated > ago(1h) and now() == datetime('2027-01-01T12:00:00Z')"
    ).ops[0][1]
    assert azure_kql_eval.value(node, {"TimeGenerated": NOW}, env, 0) is True
    assert (
        azure_kql_eval.value(azure_kql.parse("T | where ago(2d) < now()").ops[0][1], {}, env, 0)
        is True
    )


def test_a_function_and_an_arithmetic_type_mismatch_are_handled() -> None:
    env = azure_kql_eval.Env(now=NOW)
    node = azure_kql.parse("T | where unknownfn(A) == 1").ops[0][1]
    with pytest.raises(Problem):
        azure_kql_eval.value(node, {"A": 1}, env, 0)
    wrong_arity = azure_kql.parse("T | where strlen(A, B) == 1").ops[0][1]
    with pytest.raises(Problem):
        azure_kql_eval.value(wrong_arity, {"A": 1}, env, 0)
    assert (
        azure_kql_eval.value(azure_kql.parse("T | where 'a' + 1 == 1").ops[0][1], {}, env, 0)
        is None
    )
    assert (
        azure_kql_eval.value(azure_kql.parse("T | where 1 / 0 == 1").ops[0][1], {}, env, 0) is None
    )
    assert (
        azure_kql_eval.value(
            azure_kql.parse("T | where ago(1h) - ago(2h) > 0").ops[0][1], {}, env, 0
        )
        is None
    )


def test_a_regular_expression_without_a_result_is_refused() -> None:
    env = azure_kql_eval.Env(now=NOW)
    node = azure_kql.parse("T | where A matches regex 'x'").ops[0][1]
    with pytest.raises(Problem):
        azure_kql_eval.value(node, {"A": "x"}, env, 0)


async def test_the_pipeline_filters_sorts_projects_and_counts() -> None:
    env = azure_kql_eval.Env(now=NOW)
    rows = [
        {"TimeGenerated": NOW, "Name": "b", "Size": 2},
        {"TimeGenerated": NOW, "Name": "a", "Size": None},
        {"TimeGenerated": NOW, "Name": "c", "Size": 9},
    ]
    budget = Budget()
    ops = azure_kql.parse(
        "T | where Name != 'z' | sort by Size desc | take 2 | project Name, Size"
    ).ops
    out, columns = await azure_kql_eval.pipeline(rows, ops, env, budget)
    assert [row["Name"] for row in out] == ["c", "b"]
    assert columns == ["Name", "Size"]
    counted, names = await azure_kql_eval.pipeline(
        rows, azure_kql.parse("T | count").ops, env, budget
    )
    assert counted == [{"Count": 3}] and names == ["Count"]
    top, _ = await azure_kql_eval.pipeline(
        rows, azure_kql.parse("T | top 1 by Size asc").ops, env, budget
    )
    assert top[0]["Name"] == "b"


async def test_a_sort_of_unlike_values_is_refused() -> None:
    env = azure_kql_eval.Env(now=NOW)
    rows = [{"A": 1}, {"A": "x"}]
    with pytest.raises(Problem):
        await azure_kql_eval.pipeline(rows, azure_kql.parse("T | sort by A").ops, env, Budget())


async def test_an_empty_row_list_needs_no_regular_expression_run() -> None:
    env = azure_kql_eval.Env(now=NOW)
    assert (
        await azure_kql_eval.flags(azure_kql.parse("T | where A == 1").ops[0][1], [], env, Budget())
        == []
    )


def test_split_columns_types_and_cells() -> None:
    rows = [{"TimeGenerated": NOW, "A": None, "B": 1}, {"TimeGenerated": NOW, "A": True, "B": 2.5}]
    assert azure_kql_eval.columns_of(rows, None) == ["TimeGenerated", "A", "B"]
    assert azure_kql_eval.columns_of(rows, ["A"]) == ["A"]
    assert azure_kql_eval.type_of([None, True]) == "bool"
    assert azure_kql_eval.type_of([None, 3]) == "long"
    assert azure_kql_eval.type_of([1.5]) == "real"
    assert azure_kql_eval.type_of([NOW]) == "datetime"
    assert azure_kql_eval.type_of([timedelta(seconds=1)]) == "timespan"
    assert azure_kql_eval.type_of([{"x": 1}]) == "dynamic"
    assert azure_kql_eval.type_of([[1]]) == "dynamic"
    assert azure_kql_eval.type_of([]) == "string"
    assert azure_kql_eval.type_of(["x"]) == "string"
    assert azure_kql_eval.cell(NOW) == "2027-01-01T12:00:00Z"
    assert azure_kql_eval.cell(timedelta(seconds=60)) == "0:01:00"
    assert azure_kql_eval.cell(5) == 5


def test_the_leading_where_is_split_from_the_rest() -> None:
    ops = azure_kql.parse("T | where A == 1 | take 2").ops
    where, rest = azure_kql_eval.split_leading_where(ops)
    assert where == ops[0][1] and rest == (("take", 2),)
    assert azure_kql_eval.split_leading_where(azure_kql.parse("T | take 2").ops) == (
        None,
        (("take", 2),),
    )


# The route table.


def test_the_route_table_finds_calls_and_refuses_the_rest() -> None:
    route, names = azure_routes.find("POST", "/v1/workspaces/w1/query")
    assert route.api == "logs" and names == {"workspace": "w1"}
    route, names = azure_routes.find(
        "PUT", "/subscriptions/s1/resourceGroups/g1/providers/Microsoft.Insights/metricAlerts/a1"
    )
    assert route.api == "arm" and names == {"sub": "s1", "rg": "g1", "name": "a1"}
    route, names = azure_routes.find(
        "GET",
        "/subscriptions/s1/resourceGroups/g1/providers/Microsoft.Insights/actionGroups/g/notificationStatus/n1",
    )
    assert names["notificationId"] == "n1"
    with pytest.raises(Refused) as not_allowed:
        azure_routes.find("DELETE", "/v1/workspaces/w1/query")
    assert not_allowed.value.status == 405
    with pytest.raises(Refused) as unknown:
        azure_routes.find("GET", "/nothing/here")
    assert unknown.value.status == 404


def test_the_claims_cover_the_azure_paths_only() -> None:
    assert azure.matches("/dataCollectionRules/dcr-1/streams/Custom-T", "", {})
    assert azure.matches("/v1/$batch", "", {})
    assert azure.matches(
        "/v1/subscriptions/s/resourceGroups/g/providers/Microsoft.OperationalInsights/workspaces/w/query",
        "",
        {},
    )
    assert azure.matches("/subscriptions/s/metrics:getBatch", "", {})
    assert azure.matches(
        "/subscriptions/s/resourceGroups/g/providers/Microsoft.Compute/virtualMachines/vm/metrics",
        "",
        {},
    )
    assert azure.matches("/subscriptions/s/providers/Microsoft.Insights/actionGroups", "", {})
    assert not azure.matches("/v2/entries:write", "", {})
    assert not azure.matches("/20200831/", "", {})


def test_the_error_names_and_the_kinds_agree() -> None:
    assert set(NAMES) == set(KINDS)
    assert NAMES["missing"] == ("ResourceNotFound", 404)
    assert NAMES["too_large"] == ("RequestEntityTooLarge", 413)
    assert azure.NAMES is NAMES
    assert (
        azure.render(Refused("X", "msg", 400), Request("GET", "/", "", {}, b"", "r1")).status_code
        == 400
    )


# Shared helpers.


def test_arm_ids_and_keys_round_trip_in_lower_case() -> None:
    text = arm_id("Sub1", "Group1", "metricAlerts", "Alert1")
    assert (
        text == "/subscriptions/Sub1/resourceGroups/Group1"
        "/providers/Microsoft.Insights/metricAlerts/Alert1"
    )
    assert arm_key(text, "metricalerts") == ("/subscriptions/sub1/resourcegroups/group1", "alert1")
    assert problem_kind(lambda: arm_key(text, "actiongroups")) == "invalid"
    assert (
        problem_kind(lambda: arm_key("/subscriptions/s/resourceGroups/g", "metricalerts"))
        == "invalid"
    )


def test_bodies_and_query_values_are_read_or_refused() -> None:
    assert json_body(Request("POST", "/", "", {}, b"", "r")) is None
    assert json_body(Request("POST", "/", "", {}, b'{"a": 1}', "r")) == {"a": 1}
    assert problem_kind(lambda: json_body(Request("POST", "/", "", {}, b"{", "r"))) == "invalid"
    assert first({"a": ["x", "y"]}, "a") == "x"
    assert first({}, "a") is None
    assert text_of("x", "name") == "x"
    assert problem_kind(lambda: text_of("", "name")) == "invalid"
    assert problem_kind(lambda: text_of(3, "name")) == "invalid"
    assert list_of([1], "l") == [1]
    assert problem_kind(lambda: list_of({}, "l")) == "invalid"
    assert error_body("C", "m") == {"error": {"code": "C", "message": "m"}}


def test_an_audience_is_checked_for_its_api_only() -> None:
    assert azure_auth.AUDIENCES["arm"] == "https://management.azure.com/"
    key_caller = Caller("key", None, None, monitor_prefix="ok")
    azure_auth.allow(key_caller, "ok")
    assert problem_kind(lambda: azure_auth.allow(key_caller, "no")) == "denied"


# Rules, checks and groups.


def _rule(**overrides: Any) -> dict[str, Any]:
    props: dict[str, Any] = {
        "severity": 2,
        "enabled": True,
        "scopes": [
            "/subscriptions/s/resourceGroups/g/providers/Microsoft.Compute/virtualMachines/VM1"
        ],
        "evaluationFrequency": "PT1M",
        "windowSize": "PT5M",
        "criteria": {
            "odata.type": "Microsoft.Azure.Monitor.SingleResourceMultipleMetricCriteria",
            "allOf": [
                {
                    "criterionType": "StaticThresholdCriterion",
                    "name": "cpu",
                    "metricName": "Percentage CPU",
                    "metricNamespace": "Microsoft.Compute/virtualMachines",
                    "operator": "GreaterThan",
                    "threshold": 80,
                    "timeAggregation": "Average",
                    "dimensions": [{"name": "Host", "operator": "Include", "values": ["*"]}],
                }
            ],
        },
        "actions": [
            {
                "actionGroupId": (
                    "/subscriptions/s/resourceGroups/g/providers/Microsoft.Insights/actionGroups/ag"
                )
            }
        ],
    }
    props.update(overrides)
    return {"properties": props}


def test_a_metric_alert_body_is_checked_and_kept_as_the_rule() -> None:
    rule, period, action_ids = azure_alerts.parse_rule(_rule())
    assert period == 60 and rule["window"] == 300
    assert rule["scopes"] == [
        "/subscriptions/s/resourcegroups/g/providers/microsoft.compute/virtualmachines/vm1"
    ]
    assert rule["criteria"][0]["threshold"] == 80.0
    assert action_ids == [
        "/subscriptions/s/resourceGroups/g/providers/Microsoft.Insights/actionGroups/ag"
    ]


@pytest.mark.parametrize(
    "body",
    [
        {},
        {"properties": []},
        _rule(severity=9),
        _rule(severity=True),
        _rule(enabled="yes"),
        _rule(scopes=[]),
        _rule(scopes=["/other/x"]),
        _rule(evaluationFrequency="PT30S"),
        _rule(windowSize="P2D"),
        _rule(windowSize="PT1M", evaluationFrequency="PT5M"),
        _rule(criteria=[]),
        _rule(criteria={"odata.type": "Microsoft.Azure.Monitor.PromQLCriteria", "allOf": [{}]}),
        _rule(
            criteria={
                "odata.type": "Microsoft.Azure.Monitor.SingleResourceMultipleMetricCriteria",
                "allOf": [],
            }
        ),
        _rule(actions=[1]),
        _rule(actions=[{"actionGroupId": 5}]),
    ],
)
def test_a_metric_alert_body_that_is_wrong_is_refused(body: dict[str, Any]) -> None:
    assert problem_kind(lambda: azure_alerts.parse_rule(body)) == "invalid"


def _criterion(**overrides: Any) -> dict[str, Any]:
    item: dict[str, Any] = {
        "criterionType": "StaticThresholdCriterion",
        "name": "c",
        "metricName": "m",
        "metricNamespace": "n",
        "operator": "LessThan",
        "threshold": 1,
        "timeAggregation": "Total",
    }
    item.update(overrides)
    return item


@pytest.mark.parametrize(
    "item",
    [
        "not an object",
        _criterion(criterionType="DynamicThresholdCriterion"),
        _criterion(criterionType="WebtestLocationAvailabilityCriteria"),
        _criterion(operator="Near"),
        _criterion(threshold="high"),
        _criterion(threshold=True),
        _criterion(timeAggregation="Median"),
        _criterion(name=""),
        _criterion(dimensions=[{"name": "d", "operator": "Near", "values": []}]),
        _criterion(dimensions=[{"name": "d", "operator": "Include", "values": [1]}]),
        _criterion(dimensions=["x"]),
    ],
)
def test_a_criterion_that_is_wrong_or_not_run_is_refused(item: Any) -> None:
    body = _rule(
        criteria={
            "odata.type": "Microsoft.Azure.Monitor.SingleResourceMultipleMetricCriteria",
            "allOf": [item],
        }
    )
    assert problem_kind(lambda: azure_alerts.parse_rule(body)) == "invalid"


def test_the_criterion_dimensions_match_as_the_filter_says() -> None:
    labels = {"Host": "web-1", "Zone": "a"}
    assert azure_alarms.labels_pass(
        labels, [{"name": "Host", "operator": "Include", "values": ["web-1"]}]
    )
    assert not azure_alarms.labels_pass(
        labels, [{"name": "Host", "operator": "Include", "values": ["db"]}]
    )
    assert azure_alarms.labels_pass(
        labels, [{"name": "Host", "operator": "Include", "values": ["*"]}]
    )
    assert not azure_alarms.labels_pass(
        {}, [{"name": "Host", "operator": "Include", "values": ["*"]}]
    )
    assert azure_alarms.labels_pass(
        labels, [{"name": "Host", "operator": "Exclude", "values": ["db"]}]
    )
    assert azure_alarms.labels_pass({}, [{"name": "Host", "operator": "Exclude", "values": ["db"]}])
    assert azure_alarms.labels_pass(
        labels, [{"name": "Host", "operator": "StartsWith", "values": ["web"]}]
    )
    assert not azure_alarms.labels_pass(
        {}, [{"name": "Host", "operator": "StartsWith", "values": ["web"]}]
    )


def test_receivers_become_actions_and_the_disabled_ones_are_left_out() -> None:
    groups = [
        {
            "enabled": True,
            "webhookReceivers": [
                {"name": "w", "serviceUri": "https://h.example/x"},
                {"name": "off", "serviceUri": "https://h/x", "status": "Disabled"},
            ],
            "emailReceivers": [{"name": "e", "emailAddress": "a@example.com"}],
            "smsReceivers": [{"name": "s", "countryCode": "1", "phoneNumber": "2"}],
        },
        {"enabled": False, "webhookReceivers": [{"name": "never", "serviceUri": "https://h/y"}]},
    ]
    actions = azure_alarms.actions_of(groups)
    assert actions == [
        Action("push", "https://h.example/x"),
        Action("email", "a@example.com"),
        Action("sms", "s"),
    ]


def test_action_group_bodies_are_checked() -> None:
    good = {
        "properties": {
            "groupShortName": "ops",
            "enabled": True,
            "webhookReceivers": [{"name": "w", "serviceUri": "https://h/x"}],
            "isGlobal": None,
        }
    }
    assert azure_groups._checked(good)["groupShortName"] == "ops"
    assert problem_kind(lambda: azure_groups._checked({})) == "invalid"
    assert (
        problem_kind(
            lambda: azure_groups._checked({"properties": {"groupShortName": "x", "enabled": "yes"}})
        )
        == "invalid"
    )
    bad_receiver = {
        "properties": {"groupShortName": "x", "enabled": True, "webhookReceivers": [{"name": "w"}]}
    }
    assert problem_kind(lambda: azure_groups._checked(bad_receiver)) == "invalid"
    runbook = {
        "properties": {
            "groupShortName": "x",
            "enabled": True,
            "automationRunbookReceivers": [
                {
                    "automationAccountId": "a",
                    "runbookName": "r",
                    "webhookResourceId": "w",
                    "isGlobalRunbook": "yes",
                }
            ],
        }
    }
    assert problem_kind(lambda: azure_groups._checked(runbook)) == "invalid"
    assert (
        problem_kind(
            lambda: azure_groups._checked(
                {"properties": {"groupShortName": "x", "enabled": True, "emailReceivers": "x"}}
            )
        )
        == "invalid"
    )


# Metric reads, pushes and filters.


def test_a_filter_reads_terms_and_refuses_the_rest() -> None:
    assert azure_metrics._filters(None) == {}
    assert azure_metrics._filters("Host eq 'web' and Zone eq '*'") == {"Host": "web", "Zone": "*"}
    assert problem_kind(lambda: azure_metrics._filters("Host ne 'web'")) == "invalid"


def test_the_order_of_a_read_is_a_statistic_and_a_direction() -> None:
    assert azure_metrics._order_of(None) is None
    assert azure_metrics._order_of("maximum desc") == ("Maximum", True)
    assert azure_metrics._order_of("sum asc") == ("Sum", False)
    assert azure_metrics._order_of("total") == ("Sum", True)
    assert problem_kind(lambda: azure_metrics._order_of("median desc")) == "invalid"
    assert problem_kind(lambda: azure_metrics._order_of("sum sideways")) == "invalid"
    assert problem_kind(lambda: azure_metrics._order_of("a b c")) == "invalid"


def test_a_read_span_has_defaults_and_the_full_interval() -> None:
    assert azure_metrics._span_of({}, NOW) == (NOW - timedelta(minutes=5), NOW, 60)
    full = {
        "starttime": ["2027-01-01T11:00:00Z"],
        "endtime": ["2027-01-01T12:00:00Z"],
        "interval": ["FULL"],
    }
    assert azure_metrics._span_of(full, NOW)[2] == 3600
    hourly = {"starttime": ["2027-01-01T11:00:00Z"], "interval": ["PT1H"]}
    assert azure_metrics._span_of(hourly, NOW)[2] == 3600
    backwards = {
        "starttime": ["2027-01-01T12:00:00Z"],
        "endtime": ["2027-01-01T11:00:00Z"],
    }
    assert problem_kind(lambda: azure_metrics._span_of(backwards, NOW)) == "invalid"


def test_the_fields_and_names_of_a_read_are_checked() -> None:
    assert azure_metrics._fields({}) == [("Average", "average")]
    assert azure_metrics._fields({"aggregation": ["Count,Total"]}) == [
        ("SampleCount", "count"),
        ("Sum", "total"),
    ]
    assert problem_kind(lambda: azure_metrics._fields({"aggregation": ["Median"]})) == "invalid"
    assert problem_kind(lambda: azure_metrics._names_of({})) == "invalid"
    assert azure_metrics._names_of({"metricnames": ["a%2b,c"]}) == ["a,b", "c"]
    assert (
        problem_kind(
            lambda: azure_metrics._names_of({"metricnames": [",".join("m" for _ in range(21))]})
        )
        == "invalid"
    )


def test_a_push_time_is_checked_against_the_clock() -> None:
    assert azure_metrics._push_time("2027-01-01T11:50:00Z", NOW) == datetime(
        2027, 1, 1, 11, 50, tzinfo=UTC
    )
    assert problem_kind(lambda: azure_metrics._push_time(None, NOW)) == "invalid"
    assert problem_kind(lambda: azure_metrics._push_time("2027-01-01T11:00:00Z", NOW)) == "invalid"
    assert problem_kind(lambda: azure_metrics._push_time("2027-01-01T13:00:00Z", NOW)) == "invalid"


def _base(**overrides: Any) -> dict[str, Any]:
    base: dict[str, Any] = {
        "metric": "Jobs",
        "namespace": "Custom",
        "dimNames": ["Queue"],
        "series": [{"dimValues": ["a"], "min": 1, "max": 3, "sum": 4, "count": 2}],
    }
    base.update(overrides)
    return base


def test_a_push_makes_one_point_per_series() -> None:
    found = azure_metrics._push_series(_base(), NOW)
    labels, point = found[0]
    assert labels == {"Queue": "a"}
    assert (point.count, point.total, point.low, point.high, point.period) == (2, 4.0, 1.0, 3.0, 60)


@pytest.mark.parametrize(
    "base",
    [
        _base(dimNames=[str(index) for index in range(11)]),
        _base(dimNames=[""]),
        _base(series=[]),
        _base(series=["x"]),
        _base(series=[{"dimValues": ["a", "b"], "min": 1, "max": 1, "sum": 1, "count": 1}]),
        _base(series=[{"dimValues": [1], "min": 1, "max": 1, "sum": 1, "count": 1}]),
        _base(series=[{"dimValues": ["a"], "min": 1, "max": 1, "sum": 1, "count": 0}]),
        _base(series=[{"dimValues": ["a"], "min": 1, "max": 1, "sum": 1, "count": True}]),
        _base(series=[{"dimValues": ["a"], "min": "1", "max": 1, "sum": 1, "count": 1}]),
    ],
)
def test_a_push_that_is_wrong_is_refused(base: dict[str, Any]) -> None:
    assert problem_kind(lambda: azure_metrics._push_series(base, NOW)) == "invalid"


# Ingestion.


def test_the_ingestion_version_and_columns_are_checked() -> None:
    azure_ingest._check_version({"api-version": ["2023-01-01"]})
    assert problem_kind(lambda: azure_ingest._check_version({})) == "invalid"
    assert (
        problem_kind(lambda: azure_ingest._check_version({"api-version": ["2020-01-01"]}))
        == "invalid"
    )
    cleaned = azure_ingest._clean({"Name": "x" * (64 * 1024 + 10), "Count": 2})
    assert len(cleaned["Name"]) == 64 * 1024 and cleaned["Count"] == 2
    assert problem_kind(lambda: azure_ingest._clean({"1bad": 1})) == "invalid"
    assert problem_kind(lambda: azure_ingest._clean({"id": 1})) == "invalid"
    assert problem_kind(lambda: azure_ingest._clean({"a" * 46: 1})) == "invalid"


def _request(body: bytes, **headers: str) -> Request:
    return Request("POST", "/", "", {"content-type": "application/json", **headers}, body, "r1")


def test_a_gzip_body_is_read_with_its_limit() -> None:
    packed = gzip.compress(b'[{"Name": "a"}]')
    assert azure_ingest._rows(_request(packed, **{"content-encoding": "gzip"})) == [{"Name": "a"}]
    assert (
        problem_kind(
            lambda: azure_ingest._rows(_request(b"not gzip", **{"content-encoding": "gzip"}))
        )
        == "invalid"
    )
    big = gzip.compress(
        b"[" + b",".join(b'{"A": "' + b"x" * 100_000 + b'"}' for _ in range(20)) + b"]"
    )
    assert (
        problem_kind(lambda: azure_ingest._rows(_request(big, **{"content-encoding": "gzip"})))
        == "too_large"
    )


def test_a_plain_body_must_be_a_json_array_of_objects() -> None:
    assert azure_ingest._rows(_request(b'[{"A": 1}]')) == [{"A": 1}]
    assert problem_kind(lambda: azure_ingest._rows(_request(b'{"A": 1}'))) == "invalid"
    assert problem_kind(lambda: azure_ingest._rows(_request(b"[1]"))) == "invalid"
    assert problem_kind(lambda: azure_ingest._rows(_request(b"[{"))) == "invalid"
    assert (
        problem_kind(lambda: azure_ingest._rows(_request(b"x" * (1024 * 1024 + 1)))) == "too_large"
    )
    plain = Request("POST", "/", "", {"content-type": "text/plain"}, b"[]", "r1")
    assert problem_kind(lambda: azure_ingest._rows(plain)) == "invalid"


def test_the_arrival_time_is_the_time_a_row_has_or_now() -> None:
    assert azure_ingest._at_of({}, NOW) == NOW
    assert azure_ingest._at_of({"TimeGenerated": "2027-01-01T11:00:00Z"}, NOW) == datetime(
        2027, 1, 1, 11, tzinfo=UTC
    )
    assert problem_kind(lambda: azure_ingest._at_of({"TimeGenerated": "soon"}, NOW)) == "invalid"


def test_the_refusal_of_a_base_problem_has_the_azure_name() -> None:
    assert azure_common.refusal(Problem("missing", "m")).code == "ResourceNotFound"
    assert azure_common.refusal(Problem("denied", "m")).status == 403
    assert azure_common.refusal(Problem("too_much", "m")).status == 429
    assert azure.INTERNAL.status == 500
    assert azure.STORE.status == 400
