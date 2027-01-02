"""Amazon's CloudWatch Logs groups, streams and events through the HTTP door, on the database: a
group is made, listed and deleted, its streams are made, listed and read, events are put and read
back in both directions, and filtered. Each refusal is checked too, and so is the monitor prefix of
a key. The calls that need another AWS service are refused. No cloud is called."""

from datetime import UTC, datetime, timedelta
from typing import Any

import httpx
import pytest
from fastapi import FastAPI

from .amazon_monitor_support import (
    add_monitor_keys,
    code_of,
    full_key,
    limited_key,
    logs,
    monitoring,
)
from .conftest import Aws

ARN = "arn:aws:logs:us-east-1:000000000000:log-group:app:*"


def now_ms() -> int:
    return int(datetime.now(UTC).timestamp() * 1000)


def ago(**delta: float) -> int:
    return int((datetime.now(UTC) - timedelta(**delta)).timestamp() * 1000)


def event(at: int, message: Any) -> dict[str, Any]:
    return {"timestamp": at, "message": message}


def refused_as(response: httpx.Response, status: int, code: str) -> None:
    assert response.status_code == status, response.text
    assert code_of(response) == code


def answer(response: httpx.Response) -> dict[str, Any]:
    assert response.status_code == 200, response.text
    body: dict[str, Any] = response.json()
    return body


@pytest.fixture
async def mon(aws: Aws, cloud: FastAPI) -> Aws:
    await add_monitor_keys(cloud)
    return full_key(aws)


@pytest.fixture
async def app(mon: Aws) -> Aws:
    """The group app with streams s1 and s2, and the group web."""
    answer(await logs(mon, "CreateLogGroup", logGroupName="app"))
    answer(await logs(mon, "CreateLogGroup", logGroupName="web"))
    answer(await logs(mon, "CreateLogStream", logGroupName="app", logStreamName="s1"))
    answer(await logs(mon, "CreateLogStream", logGroupName="app", logStreamName="s2"))
    return mon


async def put(client: Aws, stream: str, events: list[dict[str, Any]]) -> dict[str, Any]:
    return answer(
        await logs(
            client, "PutLogEvents", logGroupName="app", logStreamName=stream, logEvents=events
        )
    )


async def read(client: Aws, stream: str, **params: Any) -> dict[str, Any]:
    return answer(
        await logs(client, "GetLogEvents", logGroupName="app", logStreamName=stream, **params)
    )


def messages(out: dict[str, Any]) -> list[str]:
    return [item["message"] for item in out["events"]]


# Groups.


async def test_a_group_is_made_once_and_an_aws_name_is_refused(mon: Aws) -> None:
    refused_as(
        await logs(mon, "CreateLogGroup", logGroupName="aws/lambda"),
        400,
        "InvalidParameterException",
    )
    answer(await logs(mon, "CreateLogGroup", logGroupName="app"))
    refused_as(
        await logs(mon, "CreateLogGroup", logGroupName="app"),
        400,
        "ResourceAlreadyExistsException",
    )


async def test_a_group_with_deletion_protection_is_not_deleted(mon: Aws) -> None:
    answer(await logs(mon, "CreateLogGroup", logGroupName="guard", deletionProtectionEnabled=True))
    refused_as(
        await logs(mon, "DeleteLogGroup", logGroupName="guard"),
        400,
        "InvalidParameterException",
    )
    shown = answer(await logs(mon, "DescribeLogGroups", logGroupNamePrefix="guard"))
    assert shown["logGroups"][0]["deletionProtectionEnabled"] is True


async def test_a_deleted_group_is_no_longer_listed(app: Aws) -> None:
    answer(await logs(app, "DeleteLogGroup", logGroupName="web"))
    names = answer(await logs(app, "DescribeLogGroups"))
    assert [group["logGroupName"] for group in names["logGroups"]] == ["app"]


async def test_describe_groups_shows_each_group_with_its_filters_and_retention(app: Aws) -> None:
    answer(await logs(app, "PutRetentionPolicy", logGroupName="app", retentionInDays=7))
    filtered = await logs(
        app,
        "PutMetricFilter",
        logGroupName="app",
        filterName="errors",
        filterPattern="{ $.status = 500 }",
        metricTransformations=[
            {"metricName": "Errors", "metricNamespace": "App", "metricValue": "1"}
        ],
    )
    answer(filtered)
    view = answer(await logs(app, "DescribeLogGroups", logGroupNamePrefix="app"))["logGroups"][0]
    assert view["logGroupName"] == "app"
    assert view["metricFilterCount"] == 1
    assert view["retentionInDays"] == 7
    assert view["logGroupClass"] == "STANDARD"
    assert view["deletionProtectionEnabled"] is False
    assert view["bearerTokenAuthenticationEnabled"] is False
    assert view["storedBytes"] == 0
    assert view["arn"] == view["logGroupArn"]
    assert view["arn"].startswith("arn:aws:logs:")
    assert view["arn"].endswith(":log-group:app:*")
    assert view["creationTime"] > 0


async def test_describe_groups_pages_by_name_and_reads_arns(app: Aws) -> None:
    answer(await logs(app, "CreateLogGroup", logGroupName="app-x"))
    first = answer(await logs(app, "DescribeLogGroups", logGroupNamePrefix="app", limit=1))
    assert [g["logGroupName"] for g in first["logGroups"]] == ["app"]
    second = answer(await logs(app, "DescribeLogGroups", limit=1, nextToken=first["nextToken"]))
    assert [g["logGroupName"] for g in second["logGroups"]] == ["app-x"]
    third = answer(await logs(app, "DescribeLogGroups", limit=1, nextToken=second["nextToken"]))
    assert [g["logGroupName"] for g in third["logGroups"]] == ["web"]
    assert "nextToken" not in third
    named = answer(await logs(app, "DescribeLogGroups", logGroupIdentifiers=["web", ARN]))
    assert [g["logGroupName"] for g in named["logGroups"]] == ["app", "web"]
    clamped = answer(await logs(app, "DescribeLogGroups", limit=0))
    assert len(clamped["logGroups"]) == 1


async def test_a_limited_key_sees_and_makes_only_its_own_groups(app: Aws, aws: Aws) -> None:
    limited = limited_key(aws)
    answer(await logs(app, "CreateLogGroup", logGroupName="app-x"))
    seen = answer(await logs(limited, "DescribeLogGroups"))
    assert [g["logGroupName"] for g in seen["logGroups"]] == ["app-x"]
    refused_as(
        await logs(limited, "CreateLogGroup", logGroupName="web"),
        400,
        "AccessDeniedException",
    )


# Streams.


async def test_a_stream_is_made_once_and_deleted_once(app: Aws) -> None:
    refused_as(
        await logs(app, "CreateLogStream", logGroupName="app", logStreamName="s1"),
        400,
        "ResourceAlreadyExistsException",
    )
    answer(await logs(app, "DeleteLogStream", logGroupName="app", logStreamName="s2"))
    refused_as(
        await logs(app, "DeleteLogStream", logGroupName="app", logStreamName="s2"),
        400,
        "ResourceNotFoundException",
    )
    listed = answer(await logs(app, "DescribeLogStreams", logGroupName="app"))
    assert [s["logStreamName"] for s in listed["logStreams"]] == ["s1"]


async def test_describe_streams_orders_filters_and_shows_event_spans(app: Aws) -> None:
    for name in ("a1", "a2"):
        answer(await logs(app, "CreateLogStream", logGroupName="app", logStreamName=name))
    early, late = ago(seconds=60), ago(seconds=50)
    await put(app, "a1", [event(early, "x"), event(late, "yy")])
    await put(app, "a2", [event(ago(seconds=10), "zzz")])
    listed = answer(
        await logs(
            app,
            "DescribeLogStreams",
            logGroupName="app",
            logStreamNamePrefix="a",
            orderBy="LastEventTime",
            descending=True,
        )
    )
    assert [s["logStreamName"] for s in listed["logStreams"]] == ["a2", "a1"]
    a1 = listed["logStreams"][1]
    assert abs(a1["firstEventTimestamp"] - early) <= 1
    assert abs(a1["lastEventTimestamp"] - late) <= 1
    assert a1["lastIngestionTime"] == a1["lastEventTimestamp"]
    assert a1["storedBytes"] == 3
    assert listed["logStreams"][0]["storedBytes"] == 3
    by_name = answer(await logs(app, "DescribeLogStreams", logGroupName="app", limit=1))
    assert [s["logStreamName"] for s in by_name["logStreams"]] == ["a1"]
    ascending = answer(
        await logs(app, "DescribeLogStreams", logGroupName="app", orderBy="LastEventTime")
    )
    assert [s["logStreamName"] for s in ascending["logStreams"]] == ["s1", "s2", "a1", "a2"]
    empty = ascending["logStreams"][0]
    assert "firstEventTimestamp" not in empty
    assert empty["storedBytes"] == 0


async def test_describe_streams_of_a_missing_group_is_refused(app: Aws) -> None:
    refused_as(
        await logs(app, "DescribeLogStreams", logGroupName="ghost"),
        400,
        "ResourceNotFoundException",
    )


# Events.


async def test_events_are_read_in_order_in_both_directions(app: Aws) -> None:
    first, second, third = ago(seconds=30), ago(seconds=20), ago(seconds=10)
    await put(app, "s1", [event(first, "first"), event(second, "second"), event(third, "third")])
    head = await read(app, "s1", startFromHead=True, limit=2)
    assert messages(head) == ["first", "second"]
    assert head["events"][0]["logStreamName"] == "s1"
    assert abs(head["events"][0]["timestamp"] - first) <= 1
    assert head["events"][0]["ingestionTime"] > 0
    rest = await read(app, "s1", startFromHead=True, nextToken=head["nextForwardToken"])
    assert messages(rest) == ["third"]
    done = await read(app, "s1", startFromHead=True, nextToken=rest["nextForwardToken"])
    assert done["events"] == []
    assert done["nextForwardToken"] == rest["nextForwardToken"]
    newest = await read(app, "s1", limit=2)
    assert messages(newest) == ["second", "third"]
    older = await read(app, "s1", nextToken=newest["nextBackwardToken"])
    assert messages(older) == ["first"]


async def test_events_can_be_read_within_a_time_window(app: Aws) -> None:
    first, second, third = ago(seconds=30), ago(seconds=20), ago(seconds=10)
    await put(app, "s1", [event(first, "first"), event(second, "second"), event(third, "third")])
    later = await read(app, "s1", startFromHead=True, startTime=second)
    assert messages(later) == ["second", "third"]
    earlier = await read(app, "s1", startFromHead=True, endTime=second - 1)
    assert messages(earlier) == ["first"]


async def test_an_empty_stream_gives_no_events_and_echoes_the_token(app: Aws) -> None:
    empty = await read(app, "s2")
    assert empty["events"] == []
    assert empty["nextForwardToken"] == ""
    assert empty["nextBackwardToken"] == ""


async def test_a_bad_next_token_and_a_missing_stream_are_refused(app: Aws) -> None:
    refused_as(
        await logs(app, "GetLogEvents", logGroupName="app", logStreamName="s1", nextToken="%%%"),
        400,
        "InvalidParameterException",
    )
    refused_as(
        await logs(app, "GetLogEvents", logGroupName="app", logStreamName="ghost"),
        400,
        "ResourceNotFoundException",
    )


async def test_a_batch_puts_events_and_rejects_the_ones_outside_the_window(app: Aws) -> None:
    answer(await logs(app, "PutRetentionPolicy", logGroupName="app", retentionInDays=1))
    batch = [
        event(ago(hours=1), "ok1"),
        event(ago(days=2), "expired"),
        event(ago(days=15), "too old"),
        event(ago(hours=-3), "too new"),
        event(ago(hours=-4), "too new again"),
        event(ago(seconds=0), "ok2"),
    ]
    out = await put(app, "s1", batch)
    assert out["rejectedLogEventsInfo"] == {
        "expiredLogEventEndIndex": 1,
        "tooOldLogEventEndIndex": 2,
        "tooNewLogEventStartIndex": 3,
    }
    assert messages(await read(app, "s1", startFromHead=True)) == ["ok1", "ok2"]
    only_old = await put(app, "s2", [event(ago(days=15), "gone")])
    assert only_old["rejectedLogEventsInfo"] == {"tooOldLogEventEndIndex": 0}
    assert (await read(app, "s2"))["events"] == []


async def test_a_batch_that_spans_more_than_a_day_is_refused(app: Aws) -> None:
    refused_as(
        await logs(
            app,
            "PutLogEvents",
            logGroupName="app",
            logStreamName="s1",
            logEvents=[event(ago(hours=25), "old"), event(now_ms(), "new")],
        ),
        400,
        "InvalidParameterException",
    )
    assert (await read(app, "s1"))["events"] == []


@pytest.mark.parametrize(
    "bad",
    [
        "just text",
        {"timestamp": now_ms()},
        {"message": "no time"},
        {"timestamp": "now", "message": "text"},
        {"timestamp": True, "message": "text"},
        {"timestamp": now_ms(), "message": ""},
    ],
)
async def test_an_event_needs_a_timestamp_and_a_message(app: Aws, bad: Any) -> None:
    refused_as(
        await logs(
            app,
            "PutLogEvents",
            logGroupName="app",
            logStreamName="s1",
            logEvents=[bad],
        ),
        400,
        "InvalidParameterException",
    )


async def test_events_cannot_go_to_a_missing_stream(app: Aws) -> None:
    refused_as(
        await logs(
            app,
            "PutLogEvents",
            logGroupName="app",
            logStreamName="ghost",
            logEvents=[event(now_ms(), "lost")],
        ),
        400,
        "ResourceNotFoundException",
    )


# Filtering.


async def test_filter_events_takes_streams_names_and_pages(app: Aws) -> None:
    await put(app, "s1", [event(ago(seconds=30), "plain one"), event(ago(seconds=20), "other")])
    await put(app, "s2", [event(ago(seconds=10), "plain three")])
    found = answer(await logs(app, "FilterLogEvents", logGroupName="app", filterPattern="plain"))
    assert [e["message"] for e in found["events"]] == ["plain one", "plain three"]
    assert found["searchedLogStreams"] == []
    assert all(isinstance(e["eventId"], str) for e in found["events"])
    only_s2 = answer(
        await logs(
            app, "FilterLogEvents", logGroupName="app", logStreamNames=["s2"], filterPattern="plain"
        )
    )
    assert [e["message"] for e in only_s2["events"]] == ["plain three"]
    by_prefix = answer(
        await logs(app, "FilterLogEvents", logGroupName="app", logStreamNamePrefix="s1")
    )
    assert [e["message"] for e in by_prefix["events"]] == ["plain one", "other"]
    refused_as(
        await logs(
            app,
            "FilterLogEvents",
            logGroupName="app",
            logStreamNames=["s1"],
            logStreamNamePrefix="s",
        ),
        400,
        "InvalidParameterException",
    )
    page = answer(
        await logs(app, "FilterLogEvents", logGroupName="app", filterPattern="plain", limit=1)
    )
    assert [e["message"] for e in page["events"]] == ["plain one"]
    assert "nextToken" in page
    rest = answer(
        await logs(
            app,
            "FilterLogEvents",
            logGroupName="app",
            filterPattern="plain",
            limit=1,
            nextToken=page["nextToken"],
        )
    )
    assert [e["message"] for e in rest["events"]] == ["plain three"]
    assert "nextToken" not in rest
    newest = answer(
        await logs(
            app,
            "FilterLogEvents",
            logGroupName="app",
            filterPattern="plain",
            limit=1,
            startFromHead=False,
        )
    )
    assert [e["message"] for e in newest["events"]] == ["plain three"]
    older = answer(
        await logs(
            app,
            "FilterLogEvents",
            logGroupName="app",
            filterPattern="plain",
            limit=1,
            startFromHead=False,
            nextToken=newest["nextToken"],
        )
    )
    assert [e["message"] for e in older["events"]] == ["plain one"]


# Calls that need another service, or a feature this server does not have.


async def test_a_call_that_needs_another_service_is_refused_with_its_reason(app: Aws) -> None:
    response = await logs(
        app,
        "PutSubscriptionFilter",
        logGroupName="app",
        filterName="f",
        filterPattern="x",
        destinationArn="arn:aws:lambda:us-east-1:000000000000:function:f",
        roleArn="arn:aws:iam::000000000000:role/r",
    )
    refused_as(response, 400, "InvalidParameterException")
    assert "another AWS service" in response.json()["message"]
    unbuilt = await logs(app, "DeleteDestination", destinationName="d")
    refused_as(unbuilt, 400, "InvalidParameterException")
    assert "not built on this server" in unbuilt.json()["message"]


# The call itself: its body and its operation name.


async def test_a_call_with_no_body_reads_as_an_empty_request(mon: Aws) -> None:
    headers = {"content-type": "application/x-amz-json-1.1"}
    target = {"x-amz-target": "Logs_20140328.DescribeLogGroups"}
    response = await mon.send("POST", "/", b"", headers | target, "logs")
    assert answer(response)["logGroups"] == []


async def test_a_body_that_is_not_json_or_not_an_object_is_refused(mon: Aws) -> None:
    headers = {"content-type": "application/x-amz-json-1.1"}
    target = {"x-amz-target": "Logs_20140328.DescribeLogGroups"}
    refused_as(
        await mon.send("POST", "/", b"{not json", headers | target, "logs"),
        400,
        "InvalidParameterException",
    )
    refused_as(
        await mon.send("POST", "/", b"[1]", headers | target, "logs"),
        400,
        "InvalidParameterException",
    )


async def test_an_operation_name_that_is_not_known_is_refused(mon: Aws) -> None:
    headers = {"content-type": "application/x-amz-json-1.1"}
    target = {"x-amz-target": "Logs_20140328.NoSuchOperation"}
    refused_as(
        await mon.send("POST", "/", b"{}", headers | target, "logs"),
        404,
        "UnknownOperationException",
    )


# Groups without streams, metric filters that write points, tags by ARN, and names with colons.


def total(statistics: dict[str, Any]) -> float:
    return sum(point["Sum"] for point in statistics["Datapoints"])


async def sum_of(client: Aws, metric: str, dimensions: list[dict[str, str]] | None = None) -> float:
    now = datetime.now(UTC)
    statistics = answer(
        await monitoring(
            client,
            "GetMetricStatistics",
            Namespace="App",
            MetricName=metric,
            Dimensions=dimensions or [],
            StartTime=(now - timedelta(minutes=10)).timestamp(),
            EndTime=now.timestamp(),
            Period=60,
            Statistics=["Sum"],
        )
    )
    return total(statistics)


async def test_a_group_with_no_streams_lists_none(app: Aws) -> None:
    answer(await logs(app, "CreateLogGroup", logGroupName="empty"))
    listed = answer(await logs(app, "DescribeLogStreams", logGroupName="empty"))
    assert listed["logStreams"] == []


async def test_a_group_must_be_named_to_be_described(app: Aws) -> None:
    refused_as(await logs(app, "DescribeLogStreams"), 400, "InvalidParameterException")


async def test_a_policy_name_may_not_hold_a_colon(app: Aws) -> None:
    refused_as(
        await logs(
            app,
            "PutAccountPolicy",
            policyType="DATA_PROTECTION_POLICY",
            policyName="a:b",
            policyDocument="{}",
        ),
        400,
        "InvalidParameterException",
    )


async def test_a_metric_filter_writes_a_point_only_for_the_events_it_matches(app: Aws) -> None:
    transform = [{"metricName": "Errors", "metricNamespace": "App", "metricValue": "1"}]
    answer(
        await logs(
            app,
            "PutMetricFilter",
            logGroupName="app",
            filterName="errors",
            filterPattern="{ $.status = 500 }",
            metricTransformations=transform,
        )
    )
    await put(
        app,
        "s1",
        [event(ago(seconds=30), '{"status": 500}'), event(ago(seconds=20), '{"status": 200}')],
    )
    assert await sum_of(app, "Errors") == 1.0


async def test_a_metric_filter_takes_its_value_from_a_json_path_or_writes_nothing(app: Aws) -> None:
    transform = [
        {
            "metricName": "Bytes",
            "metricNamespace": "App",
            "metricValue": "$.bytes",
            "dimensions": {"Host": "h"},
        }
    ]
    answer(
        await logs(
            app,
            "PutMetricFilter",
            logGroupName="app",
            filterName="bytes",
            filterPattern="e",
            metricTransformations=transform,
        )
    )
    await put(
        app,
        "s2",
        [
            event(ago(seconds=9), "plain text"),
            event(ago(seconds=8), '{"other": 1}'),
            event(ago(seconds=7), '{"bytes": 7}'),
        ],
    )
    host = [{"Name": "Host", "Value": "h"}]
    assert await sum_of(app, "Bytes", host) == 7.0


async def test_a_log_group_is_tagged_by_its_arn(app: Aws) -> None:
    arn = "arn:aws:logs:us-east-1:000000000000:log-group:app"
    answer(await logs(app, "TagResource", resourceArn=arn, tags={"team": "ops"}))
    by_arn = answer(await logs(app, "ListTagsForResource", resourceArn=arn))
    assert by_arn["tags"] == {"team": "ops"}
    by_name = answer(await logs(app, "ListTagsLogGroup", logGroupName="app"))
    assert by_name["tags"] == {"team": "ops"}


async def test_a_metric_value_that_is_not_a_number_writes_nothing(app: Aws) -> None:
    transform = [
        {"metricName": "Odd", "metricNamespace": "App", "metricValue": "$.bytes"},
    ]
    answer(
        await logs(
            app,
            "PutMetricFilter",
            logGroupName="app",
            filterName="odd",
            filterPattern="e",
            metricTransformations=transform,
        )
    )
    await put(
        app,
        "s1",
        [
            event(ago(seconds=9), '{"bytes": "many"}'),
            event(ago(seconds=8), '{"bytes": {"count": 2}}'),
        ],
    )
    assert await sum_of(app, "Odd") == 0.0


async def test_query_definitions_are_listed_by_their_name_prefix(app: Aws) -> None:
    for name in ("alpha-query", "beta-query"):
        answer(
            await logs(
                app,
                "PutQueryDefinition",
                name=name,
                queryString="fields @message",
                queryDefinitionId=f"qd-{name}",
            )
        )
    listed = answer(await logs(app, "DescribeQueryDefinitions", queryDefinitionNamePrefix="alpha"))
    assert [item["name"] for item in listed["queryDefinitions"]] == ["alpha-query"]


async def test_a_key_lists_only_the_query_definitions_of_its_prefix(app: Aws, aws: Aws) -> None:
    limited = limited_key(aws)
    for name, item_id in (("app-query", "app-1"), ("ops-query", "ops-1")):
        answer(
            await logs(
                app,
                "PutQueryDefinition",
                name=name,
                queryString="fields @message",
                queryDefinitionId=item_id,
            )
        )
    listed = answer(await logs(limited, "DescribeQueryDefinitions"))
    assert [item["name"] for item in listed["queryDefinitions"]] == ["app-query"]
