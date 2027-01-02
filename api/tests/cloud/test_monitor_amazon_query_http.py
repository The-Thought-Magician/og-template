"""Amazon's CloudWatch Logs queries through the HTTP door, on the database: StartQuery runs a Logs
Insights query over our entries, and its rows are read back by GetQueryResults in pages. Also the
listing, the fields, the summaries, and the refusals of each. The key that may use every name is
made in the fixture; the key that may use only app- names sees none of the app group. No cloud."""

import uuid
from datetime import UTC, datetime
from typing import Any

import pytest
from fastapi import FastAPI

from app.cloud.monitor import amazon_queries
from app.cloud.monitor.budget import Budget

from .amazon_monitor_support import add_monitor_keys, code_of, full_key, limited_key, logs
from .conftest import Aws


@pytest.fixture
async def mon(aws: Aws, cloud: FastAPI) -> Aws:
    await add_monitor_keys(cloud)
    return full_key(aws)


@pytest.fixture
async def seeded(mon: Aws) -> Aws:
    """Groups app, web and app-x; app has streams s1 and s2 with three entries."""
    for name in ("app", "web", "app-x"):
        made = await logs(mon, "CreateLogGroup", logGroupName=name)
        assert made.status_code == 200
    for stream in ("s1", "s2"):
        made = await logs(mon, "CreateLogStream", logGroupName="app", logStreamName=stream)
        assert made.status_code == 200
    moment = int(datetime.now(UTC).timestamp() * 1000)
    first = [
        {"timestamp": moment, "message": '{"status": 500}'},
        {"timestamp": moment + 1, "message": '{"status": 200}'},
    ]
    wrote = await logs(mon, "PutLogEvents", logGroupName="app", logStreamName="s1", logEvents=first)
    assert wrote.status_code == 200
    wrote = await logs(
        mon,
        "PutLogEvents",
        logGroupName="app",
        logStreamName="s2",
        logEvents=[{"timestamp": moment + 2, "message": "plain error line"}],
    )
    assert wrote.status_code == 200
    return mon


async def start(client: Aws, query: str, **params: Any) -> str:
    now = int(datetime.now(UTC).timestamp())
    params = {"logGroupName": "app", "startTime": now - 3600, "endTime": now + 3600} | params
    response = await logs(client, "StartQuery", queryString=query, **params)
    assert response.status_code == 200, response.text
    return response.json()["queryId"]


async def results(client: Aws, query_id: str, **params: Any) -> dict[str, Any]:
    response = await logs(client, "GetQueryResults", queryId=query_id, **params)
    assert response.status_code == 200, response.text
    return response.json()


async def test_a_query_runs_and_its_rows_are_read_back(seeded: Aws) -> None:
    query_id = await start(seeded, "fields @message | filter status = 500")
    out = await results(seeded, query_id)
    assert out["status"] == "Complete"
    assert out["results"] == [[{"field": "@message", "value": '{"status": 500}'}]]
    assert out["statistics"]["recordsMatched"] == 1.0
    assert out["statistics"]["recordsScanned"] == 3.0
    assert out["statistics"]["logGroupsScanned"] == 1.0
    assert "nextToken" not in out


async def test_stats_count_the_rows_of_a_stream(seeded: Aws) -> None:
    query_id = await start(seeded, 'filter @logStream = "s2" | stats count(*) as n')
    out = await results(seeded, query_id)
    assert out["results"] == [[{"field": "n", "value": "1"}]]


async def test_a_regex_is_matched_against_its_own_field(seeded: Aws) -> None:
    by_stream = await start(seeded, "filter @logStream like /^s2$/ | fields @message")
    out = await results(seeded, by_stream)
    assert out["results"] == [[{"field": "@message", "value": "plain error line"}]]


async def test_a_bar_inside_a_regex_does_not_split_the_command(seeded: Aws) -> None:
    query_id = await start(seeded, "filter @message like /500|plain/")
    out = await results(seeded, query_id)
    assert out["statistics"]["recordsMatched"] == 2.0


async def test_get_results_pages_with_a_next_token(seeded: Aws) -> None:
    query_id = await start(seeded, "fields @message")
    first = await results(seeded, query_id, maxItems=2)
    assert len(first["results"]) == 2
    assert first["nextToken"] == "2"
    second = await results(seeded, query_id, maxItems=2, nextToken="2")
    assert len(second["results"]) == 1
    assert "nextToken" not in second


async def test_a_group_arn_names_its_group(seeded: Aws) -> None:
    arn = "arn:aws:logs:us-east-1:000000000000:log-group:app:*"
    now = int(datetime.now(UTC).timestamp())
    made = await logs(
        seeded,
        "StartQuery",
        queryString="fields @message",
        logGroupNames=[arn],
        startTime=now - 3600,
        endTime=now + 3600,
    )
    assert made.status_code == 200
    query_id = made.json()["queryId"]
    out = await results(seeded, query_id)
    assert out["statistics"]["logGroupsScanned"] == 1.0
    groups = await logs(seeded, "ListLogGroupsForQuery", queryId=query_id)
    assert groups.json()["logGroupIdentifiers"] == ["app"]


async def test_describe_queries_lists_the_queries_of_the_key(seeded: Aws) -> None:
    query_id = await start(seeded, "fields @message")
    listed = await logs(seeded, "DescribeQueries")
    assert listed.status_code == 200
    [found] = [q for q in listed.json()["queries"] if q["queryId"] == query_id]
    assert found["logGroupName"] == "app"
    assert found["queryLanguage"] == "CWLI"
    assert found["status"] == "Complete"
    by_status = await logs(seeded, "DescribeQueries", status="Failed")
    assert by_status.json()["queries"] == []
    by_group = await logs(seeded, "DescribeQueries", logGroupName="web")
    assert by_group.json()["queries"] == []


async def test_describe_queries_hides_a_query_of_a_group_outside_the_prefix(seeded: Aws) -> None:
    await start(seeded, "fields @message")
    limited = await logs(limited_key(seeded), "DescribeQueries")
    assert limited.status_code == 200
    assert limited.json()["queries"] == []


async def test_stop_query_of_a_complete_query_says_it_did_not_stop(seeded: Aws) -> None:
    query_id = await start(seeded, "fields @message")
    stopped = await logs(seeded, "StopQuery", queryId=query_id)
    assert stopped.status_code == 200
    assert stopped.json() == {"success": False}


async def test_list_log_groups_for_query_names_the_group(seeded: Aws) -> None:
    query_id = await start(seeded, "fields @message")
    out = await logs(seeded, "ListLogGroupsForQuery", queryId=query_id)
    assert out.status_code == 200
    assert out.json()["logGroupIdentifiers"] == ["app"]


async def test_group_fields_count_the_fields_of_the_newest_entries(seeded: Aws) -> None:
    out = await logs(seeded, "GetLogGroupFields", logGroupName="app")
    assert out.status_code == 200
    # Two of the three entries hold the field status, so it is in 67 percent.
    assert out.json()["logGroupFields"] == [{"name": "status", "percent": 67}]


async def test_group_fields_take_a_group_arn(seeded: Aws) -> None:
    arn = "arn:aws:logs:us-east-1:000000000000:log-group:app:*"
    out = await logs(seeded, "GetLogGroupFields", logGroupIdentifier=arn)
    assert out.status_code == 200
    assert out.json()["logGroupFields"] == [{"name": "status", "percent": 67}]


async def test_aggregate_summaries_count_the_groups_by_class(seeded: Aws) -> None:
    out = await logs(seeded, "ListAggregateLogGroupSummaries")
    assert out.status_code == 200
    assert out.json()["aggregateLogGroupSummaries"] == [
        {"logGroupCount": 3, "groupingIdentifiers": [{"key": "logGroupClass", "value": "STANDARD"}]}
    ]


async def test_aggregate_summaries_of_a_class_with_no_groups_are_empty(seeded: Aws) -> None:
    out = await logs(seeded, "ListAggregateLogGroupSummaries", logGroupClass="INFREQUENT_ACCESS")
    assert out.json()["aggregateLogGroupSummaries"] == []


async def test_aggregate_summaries_count_only_the_prefix_of_the_key(seeded: Aws) -> None:
    out = await logs(limited_key(seeded), "ListAggregateLogGroupSummaries")
    assert out.status_code == 200
    assert out.json()["aggregateLogGroupSummaries"] == [
        {"logGroupCount": 1, "groupingIdentifiers": [{"key": "logGroupClass", "value": "STANDARD"}]}
    ]


async def test_a_query_of_another_key_group_is_not_found(seeded: Aws) -> None:
    query_id = await start(seeded, "fields @message")
    limited = limited_key(seeded)
    for op, params in (
        ("GetQueryResults", {"queryId": query_id}),
        ("StopQuery", {"queryId": query_id}),
        ("ListLogGroupsForQuery", {"queryId": query_id}),
    ):
        response = await logs(limited, op, **params)
        assert response.status_code == 400, op
        assert code_of(response) == "ResourceNotFoundException", op


async def test_an_unknown_query_is_not_found(seeded: Aws) -> None:
    for op in ("GetQueryResults", "StopQuery", "ListLogGroupsForQuery"):
        response = await logs(seeded, op, queryId="no-such-query")
        assert code_of(response) == "ResourceNotFoundException", op


async def test_start_query_refuses_a_language_it_does_not_build(seeded: Aws) -> None:
    response = await logs(
        seeded,
        "StartQuery",
        queryLanguage="SQL",
        queryString="x",
        logGroupName="app",
        startTime=1,
        endTime=2,
    )
    assert response.status_code == 400
    assert code_of(response) == "InvalidParameterException"


async def test_start_query_refuses_a_start_not_before_its_end(seeded: Aws) -> None:
    response = await logs(
        seeded,
        "StartQuery",
        queryString="fields @message",
        logGroupName="app",
        startTime=20,
        endTime=10,
    )
    assert code_of(response) == "InvalidParameterException"


async def test_start_query_refuses_a_query_it_cannot_read(seeded: Aws) -> None:
    response = await logs(
        seeded,
        "StartQuery",
        queryString="parse @message",
        logGroupName="app",
        startTime=1,
        endTime=2,
    )
    assert response.status_code == 400
    assert code_of(response) == "MalformedQueryException"


@pytest.mark.parametrize(
    "query",
    [
        "filter @message like /(a/",
        "filter @message like /(a)\\1/",
        "filter @message like /(a+)+/",
        'filter @message like "unclosed',
    ],
)
async def test_start_query_refuses_a_regex_it_will_not_run(seeded: Aws, query: str) -> None:
    response = await logs(
        seeded, "StartQuery", queryString=query, logGroupName="app", startTime=1, endTime=2
    )
    assert response.status_code == 400
    assert code_of(response) == "MalformedQueryException"


async def test_start_query_refuses_more_than_fifty_groups(seeded: Aws) -> None:
    names = [f"g{index}" for index in range(51)]
    response = await logs(
        seeded,
        "StartQuery",
        queryString="fields @message",
        logGroupNames=names,
        startTime=1,
        endTime=2,
    )
    assert code_of(response) == "InvalidParameterException"


async def test_start_query_refuses_a_query_with_no_group(seeded: Aws) -> None:
    response = await logs(
        seeded, "StartQuery", queryString="fields @message", startTime=1, endTime=2
    )
    assert code_of(response) == "InvalidParameterException"


async def test_start_query_refuses_a_missing_group(seeded: Aws) -> None:
    response = await logs(
        seeded,
        "StartQuery",
        queryString="fields @message",
        logGroupName="nope",
        startTime=1,
        endTime=2,
    )
    assert code_of(response) == "ResourceNotFoundException"


async def test_start_query_refuses_a_group_outside_the_key_prefix(seeded: Aws) -> None:
    response = await logs(
        limited_key(seeded),
        "StartQuery",
        queryString="fields @message",
        logGroupName="app",
        startTime=1,
        endTime=2,
    )
    assert response.status_code == 400
    assert code_of(response) == "AccessDeniedException"


async def test_start_query_refuses_a_query_that_reads_too_much(
    seeded: Aws, monkeypatch: pytest.MonkeyPatch
) -> None:
    # The budget allows two rows, and the group has three entries.
    monkeypatch.setattr(amazon_queries, "Budget", lambda: Budget(rows=2))
    response = await logs(
        seeded,
        "StartQuery",
        queryString="fields @message",
        logGroupName="app",
        startTime=1,
        endTime=2**31,
    )
    assert response.status_code == 400
    assert code_of(response) == "LimitExceededException"


async def test_a_regex_that_runs_too_long_is_stopped(
    seeded: Aws, monkeypatch: pytest.MonkeyPatch
) -> None:
    # A long message and a repeated-star pattern take far longer than half a second, so the read is
    # refused as too much and the regex process is killed. The server keeps answering afterwards.
    moment = int(datetime.now(UTC).timestamp() * 1000)
    wrote = await logs(
        seeded,
        "PutLogEvents",
        logGroupName="app",
        logStreamName="s1",
        logEvents=[{"timestamp": moment + 5, "message": "a" * 3000}],
    )
    assert wrote.status_code == 200
    monkeypatch.setattr(amazon_queries, "Budget", lambda: Budget(seconds=0.5))
    response = await logs(
        seeded,
        "StartQuery",
        queryString="filter @message like /a*a*a*a*a*a*b/",
        logGroupName="app",
        startTime=1,
        endTime=2**31,
    )
    assert response.status_code == 400
    assert code_of(response) == "LimitExceededException"
    monkeypatch.undo()
    assert (await logs(seeded, "DescribeQueries")).status_code == 200


async def test_get_results_refuses_a_token_it_did_not_give(seeded: Aws) -> None:
    query_id = await start(seeded, "fields @message")
    for token in ("abc", "-1", "1.5"):
        response = await logs(seeded, "GetQueryResults", queryId=query_id, nextToken=token)
        assert code_of(response) == "InvalidParameterException", token


async def test_get_results_refuses_a_page_size_outside_the_range(seeded: Aws) -> None:
    query_id = await start(seeded, "fields @message")
    for size in (0, -3, 10_001):
        response = await logs(seeded, "GetQueryResults", queryId=query_id, maxItems=size)
        assert code_of(response) == "InvalidParameterException", size


async def test_describe_queries_refuses_a_count_outside_the_range(seeded: Aws) -> None:
    for count in (0, -1, 1001):
        response = await logs(seeded, "DescribeQueries", maxResults=count)
        assert code_of(response) == "InvalidParameterException", count


async def test_aggregate_summaries_refuse_an_unknown_class(seeded: Aws) -> None:
    response = await logs(seeded, "ListAggregateLogGroupSummaries", logGroupClass="COLD")
    assert code_of(response) == "InvalidParameterException"


async def test_group_fields_refuse_an_arn_that_is_not_ours(seeded: Aws) -> None:
    response = await logs(seeded, "GetLogGroupFields", logGroupIdentifier="arn:aws:s3:::bucket")
    assert code_of(response) == "InvalidParameterException"


async def test_group_fields_of_a_missing_group_are_not_found(seeded: Aws) -> None:
    response = await logs(seeded, "GetLogGroupFields", logGroupName="nope")
    assert code_of(response) == "ResourceNotFoundException"


async def test_group_fields_of_a_group_outside_the_prefix_are_denied(seeded: Aws) -> None:
    response = await logs(limited_key(seeded), "GetLogGroupFields", logGroupName="app")
    assert code_of(response) == "AccessDeniedException"


async def test_describe_queries_of_a_key_are_not_hidden_by_other_keys_queries(
    seeded: Aws, monkeypatch: pytest.MonkeyPatch
) -> None:
    # The read limit is small, so a query of another key would push this key's query out of it.
    monkeypatch.setattr(amazon_queries, "MAX_QUERIES_READ", 2)
    for _ in range(4):
        await start(seeded, "fields @message", logGroupName="web")
    mine = await start(seeded, "fields @message", logGroupName="app-x")
    listed = await logs(limited_key(seeded), "DescribeQueries")
    assert listed.status_code == 200
    assert [query["queryId"] for query in listed.json()["queries"]] == [mine]


async def test_put_query_definition_without_an_id_makes_one(seeded: Aws) -> None:
    made = await logs(seeded, "PutQueryDefinition", name="gamma", queryString="fields @message")
    assert made.status_code == 200, made.text
    query_id = made.json()["queryDefinitionId"]
    assert str(uuid.UUID(query_id)) == query_id
    listed = await logs(seeded, "DescribeQueryDefinitions")
    assert query_id in [item["queryDefinitionId"] for item in listed.json()["queryDefinitions"]]


async def test_a_key_without_a_prefix_sees_no_queries_or_summaries(seeded: Aws, aws: Aws) -> None:
    none = Aws(aws.http, "test-none", "test-none-secret")
    queries = await logs(none, "DescribeQueries")
    assert queries.status_code == 200, queries.text
    assert queries.json()["queries"] == []
    summaries = await logs(none, "ListAggregateLogGroupSummaries", groupBy="LogGroupClass")
    assert summaries.status_code == 200, summaries.text
    assert summaries.json()["aggregateLogGroupSummaries"] == []


async def test_a_query_returns_at_most_the_result_limit(
    seeded: Aws, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(amazon_queries, "MAX_RESULTS", 2)
    out = await results(seeded, await start(seeded, "fields @message"))
    assert len(out["results"]) == 2
