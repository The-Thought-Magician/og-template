"""Amazon's CloudWatch Logs metric filters through the HTTP door, on the database: a filter is put,
described and deleted; a matching event writes a point of its metric, which CloudWatch reads back
as statistics; TestMetricFilter reports the matches; subscription filters are stored empty. Each
refusal is checked too. The key that may use every name is made in the fixture. No cloud is
called."""

from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from fastapi import FastAPI

from app.cloud.monitor import amazon_filters

from .amazon_monitor_support import (
    add_monitor_keys,
    code_of,
    full_key,
    limited_key,
    logs,
    monitoring,
)
from .conftest import Aws

ERRORS = [{"metricName": "Errors", "metricNamespace": "App", "metricValue": "1"}]


@pytest.fixture
async def mon(aws: Aws, cloud: FastAPI) -> Aws:
    await add_monitor_keys(cloud)
    return full_key(aws)


@pytest.fixture
async def app(mon: Aws) -> Aws:
    made = await logs(mon, "CreateLogGroup", logGroupName="app")
    assert made.status_code == 200
    made = await logs(mon, "CreateLogStream", logGroupName="app", logStreamName="s1")
    assert made.status_code == 200
    return mon


async def put_filter(
    client: Aws,
    name: str = "errors",
    pattern: str = "{ $.status = 500 }",
    transforms: Any = ERRORS,
    group: str = "app",
) -> Any:
    return await logs(
        client,
        "PutMetricFilter",
        logGroupName=group,
        filterName=name,
        filterPattern=pattern,
        metricTransformations=transforms,
    )


async def sum_of(client: Aws, metric: str, namespace: str = "App") -> float:
    now = datetime.now(UTC)
    out = await monitoring(
        client,
        "GetMetricStatistics",
        Namespace=namespace,
        MetricName=metric,
        StartTime=(now - timedelta(hours=1)).timestamp(),
        EndTime=(now + timedelta(hours=1)).timestamp(),
        Period=60,
        Statistics=["Sum"],
    )
    assert out.status_code == 200, out.text
    return sum(point["Sum"] for point in out.json()["Datapoints"])


async def write(client: Aws, messages: list[str]) -> None:
    moment = int(datetime.now(UTC).timestamp() * 1000)
    events = [{"timestamp": moment + index, "message": text} for index, text in enumerate(messages)]
    wrote = await logs(
        client, "PutLogEvents", logGroupName="app", logStreamName="s1", logEvents=events
    )
    assert wrote.status_code == 200, wrote.text


async def test_a_metric_filter_is_put_described_and_deleted(app: Aws) -> None:
    assert (await put_filter(app)).status_code == 200
    described = await logs(app, "DescribeMetricFilters", logGroupName="app")
    assert described.status_code == 200
    [found] = described.json()["metricFilters"]
    assert found["filterName"] == "errors"
    assert found["filterPattern"] == "{ $.status = 500 }"
    assert found["logGroupName"] == "app"
    assert (
        await logs(app, "DeleteMetricFilter", logGroupName="app", filterName="errors")
    ).status_code == 200
    assert (await logs(app, "DescribeMetricFilters", logGroupName="app")).json()[
        "metricFilters"
    ] == []


async def test_a_put_again_replaces_the_filter(app: Aws) -> None:
    assert (await put_filter(app, pattern="{ $.status = 500 }")).status_code == 200
    assert (await put_filter(app, pattern="{ $.status = 404 }")).status_code == 200
    [found] = (await logs(app, "DescribeMetricFilters", logGroupName="app")).json()["metricFilters"]
    assert found["filterPattern"] == "{ $.status = 404 }"


async def test_describe_metric_filters_by_name_prefix(app: Aws) -> None:
    await put_filter(app, name="errors")
    await put_filter(
        app,
        name="latency",
        transforms=[{"metricName": "Latency", "metricNamespace": "App", "metricValue": "$.ms"}],
    )
    out = await logs(app, "DescribeMetricFilters", logGroupName="app", filterNamePrefix="lat")
    assert [item["filterName"] for item in out.json()["metricFilters"]] == ["latency"]


async def test_a_matching_event_writes_the_value_of_its_path(app: Aws) -> None:
    transforms = [{"metricName": "Latency", "metricNamespace": "App", "metricValue": "$.latency"}]
    await put_filter(app, name="slow", pattern="{ $.latency > 0 }", transforms=transforms)
    await write(app, ['{"latency": 7}', '{"latency": 3}', '{"other": 1}'])
    assert await sum_of(app, "Latency") == 10.0


async def test_a_matching_event_with_a_default_value_writes_that_value(app: Aws) -> None:
    transforms = [{"metricName": "Hits", "metricNamespace": "App", "defaultValue": 1.0}]
    await put_filter(app, name="hits", pattern="ERROR", transforms=transforms)
    await write(app, ["an ERROR one", "an ERROR two", "fine"])
    assert await sum_of(app, "Hits") == 2.0


async def test_a_plain_filter_with_a_constant_value_counts_its_matches(app: Aws) -> None:
    await put_filter(app, name="plain", pattern="ERROR", transforms=ERRORS)
    await write(app, ["ERROR here", "fine"])
    assert await sum_of(app, "Errors") == 1.0


async def test_a_message_that_is_not_json_writes_nothing_for_a_json_filter(app: Aws) -> None:
    await put_filter(app)
    await write(app, ["not json at all"])
    assert await sum_of(app, "Errors") == 0.0


async def test_test_metric_filter_reports_the_matching_messages(app: Aws) -> None:
    out = await logs(
        app,
        "TestMetricFilter",
        filterPattern="{ $.status = 500 }",
        logEventMessages=['{"status": 500}', '{"status": 200}', 17],
    )
    assert out.status_code == 200
    assert out.json()["matches"] == [
        {"eventNumber": 1, "eventMessage": '{"status": 500}', "extractedValues": {}}
    ]


async def test_subscription_filters_are_empty_and_delete_finds_none(app: Aws) -> None:
    listed = await logs(app, "DescribeSubscriptionFilters", logGroupName="app")
    assert listed.status_code == 200
    assert listed.json()["subscriptionFilters"] == []
    removed = await logs(app, "DeleteSubscriptionFilter", logGroupName="app", filterName="none")
    assert code_of(removed) == "ResourceNotFoundException"


async def test_deleting_a_group_removes_its_metric_filters(app: Aws) -> None:
    await put_filter(app)
    assert (await logs(app, "DeleteLogGroup", logGroupName="app")).status_code == 200
    assert (await logs(app, "CreateLogGroup", logGroupName="app")).status_code == 200
    assert (await logs(app, "DescribeMetricFilters", logGroupName="app")).json()[
        "metricFilters"
    ] == []


@pytest.mark.parametrize(
    "transforms",
    [
        [],
        [ERRORS[0], ERRORS[0]],
        [{"metricNamespace": "App", "metricValue": "1"}],
        [{"metricName": "Errors", "metricValue": "1"}],
        [{"metricName": "Errors", "metricNamespace": "App", "metricValue": "abc"}],
        [{"metricName": "Errors", "metricNamespace": "App", "metricValue": "$"}],
        [{"metricName": "Errors", "metricNamespace": "App", "metricValue": "$latency"}],
        [{"metricName": "Errors", "metricNamespace": "App", "metricValue": 5}],
        [{"metricName": "Errors", "metricNamespace": "App", "metricValue": "1", "dimensions": "x"}],
        [
            {
                "metricName": "Errors",
                "metricNamespace": "App",
                "metricValue": "1",
                "dimensions": {"a": 1},
            }
        ],
        [{"metricName": "Errors", "metricNamespace": "App", "defaultValue": "many"}],
        [{"metricName": "Errors", "metricNamespace": "App", "defaultValue": True}],
        [{"metricName": "Errors", "metricNamespace": "App", "metricValue": "1", "unit": 5}],
        "not a list",
        ["not an object"],
    ],
)
async def test_put_metric_filter_refuses_a_transformation_it_cannot_write(
    app: Aws, transforms: Any
) -> None:
    response = await put_filter(app, transforms=transforms)
    assert response.status_code == 400
    assert code_of(response) == "InvalidParameterException"


async def test_put_metric_filter_refuses_a_bad_name_or_pattern(app: Aws) -> None:
    assert code_of(await put_filter(app, name="a:b")) == "InvalidParameterException"
    assert code_of(await put_filter(app, name="x" * 513)) == "InvalidParameterException"
    assert code_of(await put_filter(app, pattern="{ a = 1 }")) == "InvalidParameterException"
    assert code_of(await put_filter(app, pattern="a" * 1025)) == "InvalidParameterException"


async def test_put_metric_filter_refuses_more_than_the_filters_a_group_may_have(
    app: Aws, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(amazon_filters, "MAX_FILTERS", 1)
    assert (await put_filter(app, name="first")).status_code == 200
    response = await put_filter(app, name="second")
    assert response.status_code == 400
    assert code_of(response) == "LimitExceededException"


async def test_put_metric_filter_on_a_missing_group_is_not_found(app: Aws) -> None:
    assert code_of(await put_filter(app, group="nope")) == "ResourceNotFoundException"


async def test_put_metric_filter_outside_the_key_prefix_is_denied(app: Aws) -> None:
    response = await put_filter(limited_key(app))
    assert response.status_code == 400
    assert code_of(response) == "AccessDeniedException"


async def test_describe_and_delete_outside_the_prefix_are_denied(app: Aws) -> None:
    await put_filter(app)
    limited = limited_key(app)
    assert (
        code_of(await logs(limited, "DescribeMetricFilters", logGroupName="app"))
        == "AccessDeniedException"
    )
    assert code_of(
        await logs(limited, "DeleteMetricFilter", logGroupName="app", filterName="errors")
    ) == ("AccessDeniedException")
    assert (
        code_of(await logs(limited, "DescribeSubscriptionFilters", logGroupName="app"))
        == "AccessDeniedException"
    )


async def test_delete_of_a_missing_filter_is_not_found(app: Aws) -> None:
    response = await logs(app, "DeleteMetricFilter", logGroupName="app", filterName="none")
    assert response.status_code == 400
    assert code_of(response) == "ResourceNotFoundException"


async def test_delete_on_a_missing_group_is_not_found(app: Aws) -> None:
    response = await logs(app, "DeleteMetricFilter", logGroupName="nope", filterName="none")
    assert code_of(response) == "ResourceNotFoundException"


async def test_describe_on_a_missing_group_is_not_found(app: Aws) -> None:
    assert (
        code_of(await logs(app, "DescribeMetricFilters", logGroupName="nope"))
        == "ResourceNotFoundException"
    )
    assert code_of(await logs(app, "DescribeSubscriptionFilters", logGroupName="nope")) == (
        "ResourceNotFoundException"
    )


async def test_test_metric_filter_refuses_a_count_outside_one_to_fifty(app: Aws) -> None:
    for messages in ([], [str(index) for index in range(51)]):
        response = await logs(app, "TestMetricFilter", filterPattern="x", logEventMessages=messages)
        assert code_of(response) == "InvalidParameterException"


async def test_test_metric_filter_refuses_a_pattern_it_cannot_read(app: Aws) -> None:
    response = await logs(
        app, "TestMetricFilter", filterPattern="{ a = 1 }", logEventMessages=["x"]
    )
    assert code_of(response) == "InvalidParameterException"


async def test_delete_subscription_on_a_missing_group_is_not_found(app: Aws) -> None:
    response = await logs(app, "DeleteSubscriptionFilter", logGroupName="nope", filterName="none")
    assert code_of(response) == "ResourceNotFoundException"
