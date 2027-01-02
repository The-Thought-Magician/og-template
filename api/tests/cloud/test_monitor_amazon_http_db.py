"""Amazon's stored-setting, Logs settings, metric, dashboard, insight rule, tag and alarm operations
through the HTTP door, on the database, with the refusals each can give. Three keys are made here:
one may use every name, one may use only names that start with app-, and one has no monitor prefix.
The alarm step is called directly, as the background loop would call it, and that loop is not
started. No cloud is called."""

import json
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from typing import Any

import httpx
import pytest
from fastapi import FastAPI

from app.cloud.auth import add_key
from app.cloud.monitor import amazon, amazon_alarms
from app.cloud.monitor.alarms import State
from app.config import Settings

from .conftest import SECRET, Aws

LOGS_TYPE = "application/x-amz-json-1.1"
METRICS_TYPE = "application/x-amz-json-1.0"
LOGS_TARGET = "Logs_20140328."
METRICS_TARGET = "GraniteServiceVersion20100801."
SNS = "arn:aws:sns:us-east-1:000000000000:ops"


@pytest.fixture
async def keys(cloud: FastAPI) -> AsyncIterator[dict[str, Aws]]:
    """Three keys: all names, names that start with app-, and no monitor prefix at all."""
    async with cloud.state.sessions.begin() as session:
        await add_key(
            session, SECRET, None, None, "test-monitor", "test-monitor-secret", monitor_prefix=""
        )
        await add_key(
            session, SECRET, None, None, "test-app", "test-app-secret", monitor_prefix="app-"
        )
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(cloud), base_url="http://test"
    ) as http:
        yield {
            "all": Aws(http, "test-monitor", "test-monitor-secret"),
            "app": Aws(http, "test-app", "test-app-secret"),
            "none": Aws(http, "test-none", "test-none-secret"),
        }


async def logs(client: Aws, op: str, **params: Any) -> httpx.Response:
    headers = {"content-type": LOGS_TYPE, "x-amz-target": LOGS_TARGET + op}
    return await client.send("POST", "/", json.dumps(params).encode(), headers, "logs")


async def cw(client: Aws, op: str, **params: Any) -> httpx.Response:
    headers = {"content-type": METRICS_TYPE, "x-amz-target": METRICS_TARGET + op}
    return await client.send("POST", "/", json.dumps(params).encode(), headers, "monitoring")


def answer(response: httpx.Response) -> dict[str, Any]:
    """The body of a call that must succeed."""
    assert response.status_code == 200, response.text
    return response.json()


def refusal(response: httpx.Response, status: int, code: str) -> None:
    """The refusal a call must give: its status and its error name."""
    assert response.status_code == status, response.text
    assert response.json()["__type"] == code


def alarm_body(name: str, **changes: Any) -> dict[str, Any]:
    body: dict[str, Any] = {
        "AlarmName": name,
        "MetricName": "Errors",
        "Namespace": "App",
        "Statistic": "Sum",
        "Period": 60,
        "EvaluationPeriods": 1,
        "Threshold": 1.0,
        "ComparisonOperator": "GreaterThanThreshold",
    }
    return body | changes


def stats_body(**changes: Any) -> dict[str, Any]:
    now = datetime.now(UTC).timestamp()
    body: dict[str, Any] = {
        "Namespace": "App",
        "MetricName": "Latency",
        "StartTime": now - 600,
        "EndTime": now,
        "Period": 60,
        "Statistics": ["Sum"],
    }
    return body | changes


# Stored settings of CloudWatch Logs: each kind is put, read, listed and removed.


async def test_account_policies_are_stored_listed_and_removed(keys: dict[str, Aws]) -> None:
    mon = keys["all"]
    policy = {"policyType": "DATA_PROTECTION_POLICY", "policyName": "p1", "policyDocument": "{}"}
    answer(await logs(mon, "PutAccountPolicy", **policy))
    listed = answer(await logs(mon, "DescribeAccountPolicies", policyType="DATA_PROTECTION_POLICY"))
    assert [item["policyName"] for item in listed["accountPolicies"]] == ["p1"]
    answer(
        await logs(mon, "DeleteAccountPolicy", policyType="DATA_PROTECTION_POLICY", policyName="p1")
    )
    assert (
        answer(await logs(mon, "DescribeAccountPolicies", policyType="DATA_PROTECTION_POLICY"))[
            "accountPolicies"
        ]
        == []
    )
    refusal(
        await logs(
            mon, "DeleteAccountPolicy", policyType="DATA_PROTECTION_POLICY", policyName="p1"
        ),
        400,
        "ResourceNotFoundException",
    )


async def test_a_policy_type_outside_the_list_is_refused(keys: dict[str, Aws]) -> None:
    refusal(
        await logs(
            keys["all"],
            "PutAccountPolicy",
            policyType="NOT_A_TYPE",
            policyName="p1",
            policyDocument="{}",
        ),
        400,
        "InvalidParameterException",
    )


async def test_resource_policies_are_stored_listed_and_removed(keys: dict[str, Aws]) -> None:
    mon = keys["all"]
    answer(await logs(mon, "PutResourcePolicy", policyName="rp", policyDocument="{}"))
    listed = answer(await logs(mon, "DescribeResourcePolicies"))
    assert [item["policyName"] for item in listed["resourcePolicies"]] == ["rp"]
    answer(await logs(mon, "DeleteResourcePolicy", policyName="rp"))
    assert answer(await logs(mon, "DescribeResourcePolicies"))["resourcePolicies"] == []
    refusal(
        await logs(mon, "PutResourcePolicy", policyDocument="{}"), 400, "InvalidParameterException"
    )


async def test_a_resource_policy_outside_the_prefix_is_refused(keys: dict[str, Aws]) -> None:
    refusal(
        await logs(keys["app"], "PutResourcePolicy", policyName="other", policyDocument="{}"),
        400,
        "AccessDeniedException",
    )
    answer(await logs(keys["app"], "PutResourcePolicy", policyName="app-one", policyDocument="{}"))
    listed = answer(await logs(keys["app"], "DescribeResourcePolicies"))
    assert [item["policyName"] for item in listed["resourcePolicies"]] == ["app-one"]


async def test_a_data_protection_policy_is_keyed_by_the_group_name_or_its_arn(
    keys: dict[str, Aws],
) -> None:
    mon = keys["all"]
    arn = "arn:aws:logs:us-east-1:000000000000:log-group:app:*"
    answer(await logs(mon, "PutDataProtectionPolicy", logGroupIdentifier=arn, policyDocument="{}"))
    got = answer(await logs(mon, "GetDataProtectionPolicy", logGroupIdentifier="app"))
    assert got["policyDocument"] == "{}"
    answer(await logs(mon, "DeleteDataProtectionPolicy", logGroupIdentifier="app"))
    refusal(
        await logs(mon, "GetDataProtectionPolicy", logGroupIdentifier="app"),
        400,
        "ResourceNotFoundException",
    )


async def test_index_policies_and_transformers_are_stored_and_removed(keys: dict[str, Aws]) -> None:
    mon = keys["all"]
    answer(await logs(mon, "PutIndexPolicy", logGroupIdentifier="app", policyDocument="{}"))
    assert len(answer(await logs(mon, "DescribeIndexPolicies"))["indexPolicies"]) == 1
    answer(await logs(mon, "DeleteIndexPolicy", logGroupIdentifier="app"))
    assert answer(await logs(mon, "DescribeIndexPolicies"))["indexPolicies"] == []
    answer(
        await logs(
            mon, "PutTransformer", logGroupIdentifier="app", transformerConfig=[{"Key": "message"}]
        )
    )
    got = answer(await logs(mon, "GetTransformer", logGroupIdentifier="app"))
    assert got["transformerConfig"] == [{"Key": "message"}]
    answer(await logs(mon, "DeleteTransformer", logGroupIdentifier="app"))
    refusal(
        await logs(mon, "GetTransformer", logGroupIdentifier="app"),
        400,
        "ResourceNotFoundException",
    )


async def test_the_storage_tier_is_kept_and_only_allowed_values_are_taken(
    keys: dict[str, Aws],
) -> None:
    mon = keys["all"]
    answer(await logs(mon, "PutStorageTierPolicy", storageTier="INTELLIGENT_TIERING"))
    assert answer(await logs(mon, "GetStorageTierPolicy"))["storageTier"] == "INTELLIGENT_TIERING"
    refusal(
        await logs(mon, "PutStorageTierPolicy", storageTier="COLD"),
        400,
        "InvalidParameterException",
    )
    refusal(
        await logs(keys["app"], "PutStorageTierPolicy", storageTier="STANDARD"),
        400,
        "AccessDeniedException",
    )


async def test_query_definitions_are_filtered_by_their_name(keys: dict[str, Aws]) -> None:
    mon = keys["all"]
    answer(
        await logs(
            mon,
            "PutQueryDefinition",
            name="alpha-query",
            queryString="fields @message",
            queryDefinitionId="qd-1",
        )
    )
    answer(
        await logs(
            mon,
            "PutQueryDefinition",
            name="beta-query",
            queryString="fields @timestamp",
            queryDefinitionId="qd-2",
        )
    )
    found = answer(await logs(mon, "DescribeQueryDefinitions", queryDefinitionNamePrefix="alpha"))
    assert [item["name"] for item in found["queryDefinitions"]] == ["alpha-query"]
    answer(await logs(mon, "DeleteQueryDefinition", queryDefinitionId="qd-1"))
    found = answer(await logs(mon, "DescribeQueryDefinitions", queryDefinitionNamePrefix="alpha"))
    assert found["queryDefinitions"] == []


async def test_lookup_tables_refuse_a_second_create_and_an_update_of_nothing(
    keys: dict[str, Aws],
) -> None:
    mon = keys["all"]
    answer(await logs(mon, "CreateLookupTable", lookupTableName="lt_one", tableBody="a,b\n1,2"))
    refusal(
        await logs(mon, "CreateLookupTable", lookupTableName="lt_one"),
        400,
        "ResourceAlreadyExistsException",
    )
    refusal(
        await logs(mon, "UpdateLookupTable", lookupTableArn="nope", description="x"),
        400,
        "ResourceNotFoundException",
    )
    answer(await logs(mon, "UpdateLookupTable", lookupTableArn="lt_one", description="second"))
    got = answer(await logs(mon, "GetLookupTable", lookupTableArn="lt_one"))
    assert got["description"] == "second"
    listed = answer(await logs(mon, "DescribeLookupTables", lookupTableNamePrefix="lt_"))
    assert [item["lookupTableName"] for item in listed["lookupTables"]] == ["lt_one"]
    answer(await logs(mon, "DeleteLookupTable", lookupTableArn="lt_one"))
    refusal(
        await logs(mon, "GetLookupTable", lookupTableArn="lt_one"), 400, "ResourceNotFoundException"
    )


async def test_field_indexes_and_configuration_templates_are_empty_lists(
    keys: dict[str, Aws],
) -> None:
    mon = keys["all"]
    assert answer(await logs(mon, "DescribeFieldIndexes"))["fieldIndexes"] == []
    assert answer(await logs(mon, "DescribeConfigurationTemplates"))["configurationTemplates"] == []


# Logs settings of a group and of other resources.


async def test_retention_takes_a_period_the_service_allows(keys: dict[str, Aws]) -> None:
    mon = keys["all"]
    answer(await logs(mon, "CreateLogGroup", logGroupName="app"))
    answer(await logs(mon, "PutRetentionPolicy", logGroupName="app", retentionInDays=7))
    refusal(
        await logs(mon, "PutRetentionPolicy", logGroupName="app", retentionInDays=8),
        400,
        "InvalidParameterException",
    )
    answer(await logs(mon, "DeleteRetentionPolicy", logGroupName="app"))
    refusal(
        await logs(mon, "PutRetentionPolicy", logGroupName="ghost", retentionInDays=7),
        400,
        "ResourceNotFoundException",
    )


async def test_deletion_protection_and_bearer_flags_take_only_booleans(
    keys: dict[str, Aws],
) -> None:
    mon = keys["all"]
    answer(await logs(mon, "CreateLogGroup", logGroupName="app"))
    answer(
        await logs(
            mon,
            "PutLogGroupDeletionProtection",
            logGroupIdentifier="app",
            deletionProtectionEnabled=True,
        )
    )
    answer(
        await logs(
            mon,
            "PutBearerTokenAuthentication",
            logGroupIdentifier="app",
            bearerTokenAuthenticationEnabled=True,
        )
    )
    refusal(
        await logs(
            mon,
            "PutLogGroupDeletionProtection",
            logGroupIdentifier="app",
            deletionProtectionEnabled="yes",
        ),
        400,
        "InvalidParameterException",
    )


async def test_group_tags_are_added_listed_removed_and_capped(keys: dict[str, Aws]) -> None:
    mon = keys["all"]
    answer(await logs(mon, "CreateLogGroup", logGroupName="app"))
    answer(await logs(mon, "TagLogGroup", logGroupName="app", tags={"a": "1", "b": "2"}))
    assert answer(await logs(mon, "ListTagsLogGroup", logGroupName="app"))["tags"] == {
        "a": "1",
        "b": "2",
    }
    answer(await logs(mon, "UntagLogGroup", logGroupName="app", tags=["a"]))
    assert answer(await logs(mon, "ListTagsLogGroup", logGroupName="app"))["tags"] == {"b": "2"}
    too_many = {f"k{i}": "v" for i in range(50)}
    refusal(
        await logs(mon, "TagLogGroup", logGroupName="app", tags=too_many),
        400,
        "InvalidParameterException",
    )
    refusal(
        await logs(mon, "UntagLogGroup", logGroupName="app", tags=[1]),
        400,
        "InvalidParameterException",
    )


async def test_resource_tags_of_another_arn_are_kept_by_its_name(keys: dict[str, Aws]) -> None:
    mon = keys["all"]
    arn = "arn:aws:logs:us-east-1:000000000000:destination:dest-1"
    answer(await logs(mon, "TagResource", resourceArn=arn, tags={"k": "v"}))
    assert answer(await logs(mon, "ListTagsForResource", resourceArn=arn))["tags"] == {"k": "v"}
    answer(await logs(mon, "UntagResource", resourceArn=arn, tagKeys=["k"]))
    assert answer(await logs(mon, "ListTagsForResource", resourceArn=arn))["tags"] == {}
    other = "arn:aws:logs:us-east-1:000000000000:destination:other"
    refusal(
        await logs(keys["app"], "TagResource", resourceArn=other, tags={"k": "v"}),
        400,
        "AccessDeniedException",
    )
    refusal(
        await logs(mon, "TagResource", resourceArn="not-an-arn", tags={"k": "v"}),
        400,
        "InvalidParameterException",
    )


# CloudWatch stored settings: mute rules, metric queries, resource configurations, enrichment.


async def test_alarm_mute_rules_are_stored_read_listed_and_removed(keys: dict[str, Aws]) -> None:
    mon = keys["all"]
    answer(await cw(mon, "PutAlarmMuteRule", Name="mute-1", Rule={"Schedule": "nightly"}))
    assert answer(await cw(mon, "GetAlarmMuteRule", AlarmMuteRuleName="mute-1"))["Name"] == "mute-1"
    assert len(answer(await cw(mon, "ListAlarmMuteRules"))["AlarmMuteRuleSummaries"]) == 1
    answer(await cw(mon, "DeleteAlarmMuteRule", AlarmMuteRuleName="mute-1"))
    refusal(await cw(mon, "GetAlarmMuteRule", AlarmMuteRuleName="mute-1"), 404, "ResourceNotFound")


async def test_metric_data_query_definitions_are_stored_read_listed_and_removed(
    keys: dict[str, Aws],
) -> None:
    mon = keys["all"]
    definition = {"Id": "mq-1", "Path": "/a", "Expression": "SUM(x)", "Type": "Metric"}
    answer(await cw(mon, "PutMetricDataQueryDefinition", **definition))
    assert (
        answer(await cw(mon, "GetMetricDataQueryDefinition", Id="mq-1"))["Expression"] == "SUM(x)"
    )
    assert len(answer(await cw(mon, "ListMetricDataQueryDefinitions"))["Items"]) == 1
    answer(await cw(mon, "DeleteMetricDataQueryDefinition", Id="mq-1"))
    refusal(await cw(mon, "GetMetricDataQueryDefinition", Id="mq-1"), 404, "ResourceNotFound")


async def test_resource_metrics_configurations_refuse_a_second_create_and_an_update_of_nothing(
    keys: dict[str, Aws],
) -> None:
    mon = keys["all"]
    arn = "arn:aws:logs:us-east-1:000000000000:log-group:app"
    answer(
        await cw(mon, "CreateResourceMetricsConfiguration", ResourceArn=arn, MetricSelections=["x"])
    )
    refusal(
        await cw(
            mon, "CreateResourceMetricsConfiguration", ResourceArn=arn, MetricSelections=["x"]
        ),
        409,
        "ResourceConflict",
    )
    answer(
        await cw(mon, "UpdateResourceMetricsConfiguration", ResourceArn=arn, MetricSelections=["y"])
    )
    got = answer(await cw(mon, "GetResourceMetricsConfiguration", ResourceArn=arn))
    assert got["ResourceMetricsConfiguration"]["MetricSelections"] == ["y"]
    missing = "arn:aws:logs:us-east-1:000000000000:log-group:other"
    refusal(
        await cw(
            mon, "UpdateResourceMetricsConfiguration", ResourceArn=missing, MetricSelections=["y"]
        ),
        404,
        "ResourceNotFound",
    )
    answer(await cw(mon, "DeleteResourceMetricsConfiguration", ResourceArn=arn))
    refusal(
        await cw(mon, "DeleteResourceMetricsConfiguration", ResourceArn=arn),
        404,
        "ResourceNotFound",
    )


async def test_otel_enrichment_is_started_updated_and_stopped(keys: dict[str, Aws]) -> None:
    mon = keys["all"]
    refusal(await cw(mon, "GetOTelEnrichment"), 404, "ResourceNotFound")
    answer(
        await cw(
            mon,
            "StartOTelEnrichment",
            IncludeFilters=[{"Namespace": "App"}],
            EnableTagEnrichment=True,
        )
    )
    assert "IncludeFilters" in answer(await cw(mon, "GetOTelEnrichment"))
    answer(await cw(mon, "UpdateOTelEnrichment", EnableTagEnrichment=False))
    answer(await cw(mon, "StopOTelEnrichment"))
    refusal(await cw(mon, "GetOTelEnrichment"), 404, "ResourceNotFound")


# Points, statistics and lists.


async def test_points_of_three_shapes_are_read_back_as_statistics(keys: dict[str, Aws]) -> None:
    mon = keys["all"]
    at = (datetime.now(UTC) - timedelta(seconds=30)).timestamp()
    data = [
        {"MetricName": "Latency", "Value": 2.0, "Timestamp": at},
        {"MetricName": "Latency", "Values": [1.0, 3.0], "Counts": [1.0, 1.0], "Timestamp": at},
        {
            "MetricName": "Latency",
            "StatisticValues": {"SampleCount": 2, "Sum": 10.0, "Minimum": 4.0, "Maximum": 6.0},
            "Timestamp": at,
        },
    ]
    answer(await cw(mon, "PutMetricData", Namespace="App", MetricData=data))
    out = answer(
        await cw(
            mon,
            "GetMetricStatistics",
            Namespace="App",
            MetricName="Latency",
            StartTime=at - 600,
            EndTime=at + 600,
            Period=60,
            Statistics=["Sum", "SampleCount", "Maximum"],
        )
    )
    points = out["Datapoints"]
    assert sum(point["Sum"] for point in points) == 16.0
    assert sum(point["SampleCount"] for point in points) == 5.0
    assert max(point["Maximum"] for point in points) == 6.0
    answer(
        await cw(
            mon,
            "GetMetricStatistics",
            Namespace="App",
            MetricName="Latency",
            StartTime=at - 600,
            EndTime=at + 600,
            Period=60,
            ExtendedStatistics=["p50"],
        )
    )


@pytest.mark.parametrize(
    "datum",
    [
        {"MetricName": "Latency"},
        {"MetricName": "Latency", "Value": True},
        {"MetricName": "Latency", "Values": []},
        {"MetricName": "Latency", "Values": [1.0, 2.0], "Counts": [1.0]},
        {"MetricName": "Latency", "Value": 1.0, "StorageResolution": 2},
        {
            "MetricName": "Latency",
            "StatisticValues": {"SampleCount": -1, "Sum": 1.0, "Minimum": 1.0, "Maximum": 1.0},
        },
        {"MetricName": "Latency", "StatisticValues": "nope"},
        {"MetricName": "", "Value": 1.0},
        {"MetricName": "Latency", "Value": 1.0, "Timestamp": 1.0},
        {"MetricName": "Latency", "Value": 1.0, "Dimensions": [{"Name": "a"}]},
    ],
)
async def test_put_metric_data_refuses_a_bad_datum(
    keys: dict[str, Aws], datum: dict[str, Any]
) -> None:
    response = await cw(keys["all"], "PutMetricData", Namespace="App", MetricData=[datum])
    refusal(response, 400, "InvalidParameterValueException")


async def test_put_metric_data_refuses_a_number_json_cannot_keep(keys: dict[str, Aws]) -> None:
    body = b'{"Namespace": "App", "MetricData": [{"MetricName": "Latency", "Value": NaN}]}'
    headers = {"content-type": METRICS_TYPE, "x-amz-target": METRICS_TARGET + "PutMetricData"}
    response = await keys["all"].send("POST", "/", body, headers, "monitoring")
    refusal(response, 400, "InvalidParameterValueException")


async def test_put_metric_data_refuses_reserved_outside_and_too_many(keys: dict[str, Aws]) -> None:
    one = [{"MetricName": "m", "Value": 1.0}]
    refusal(
        await cw(keys["all"], "PutMetricData", Namespace="AWS/EC2", MetricData=one),
        400,
        "InvalidParameterValueException",
    )
    refusal(
        await cw(keys["app"], "PutMetricData", Namespace="App", MetricData=one),
        403,
        "AccessDeniedException",
    )
    refusal(
        await cw(keys["none"], "PutMetricData", Namespace="app-x", MetricData=one),
        403,
        "AccessDeniedException",
    )
    refusal(
        await cw(keys["all"], "PutMetricData", Namespace="App", MetricData=one * 1001),
        400,
        "InvalidParameterValueException",
    )
    answer(await cw(keys["app"], "PutMetricData", Namespace="app-api", MetricData=one))


@pytest.mark.parametrize(
    "change",
    [
        {"Period": 0},
        {"Period": 90},
        # A start a month ahead is after the end of the call, however long the run takes.
        {"StartTime": datetime.now(UTC).timestamp() + 30 * 86_400},
        {"Statistics": ["Sum"], "ExtendedStatistics": ["p50"]},
        {"Statistics": None},
        {"Statistics": ["Nope"]},
        {"Statistics": [5]},
        {"StartTime": 1e18},
        {
            "Period": 1,
            "EndTime": datetime.now(UTC).timestamp(),
            "StartTime": datetime.now(UTC).timestamp() - 1441,
        },
    ],
)
async def test_get_metric_statistics_refuses_a_bad_call(
    keys: dict[str, Aws], change: dict[str, Any]
) -> None:
    refusal(
        await cw(keys["all"], "GetMetricStatistics", **stats_body(**change)),
        400,
        "InvalidParameterValueException",
    )


async def test_get_metric_statistics_refuses_a_key_outside_the_namespace(
    keys: dict[str, Aws],
) -> None:
    refusal(
        await cw(keys["app"], "GetMetricStatistics", **stats_body()), 403, "AccessDeniedException"
    )


async def test_get_metric_data_reads_a_query_and_refuses_a_bad_one(keys: dict[str, Aws]) -> None:
    mon = keys["all"]
    at = (datetime.now(UTC) - timedelta(seconds=30)).timestamp()
    answer(
        await cw(
            mon,
            "PutMetricData",
            Namespace="App",
            MetricData=[{"MetricName": "Latency", "Value": 5.0, "Timestamp": at}],
        )
    )
    query = {
        "Id": "q1",
        "MetricStat": {
            "Metric": {"Namespace": "App", "MetricName": "Latency"},
            "Period": 60,
            "Stat": "Sum",
        },
    }
    window = {"StartTime": at - 600, "EndTime": at + 600}
    fine_query = {
        "Id": "q3",
        "MetricStat": {
            "Metric": {"Namespace": "App", "MetricName": "Latency"},
            "Period": 1,
            "Stat": "Sum",
        },
    }
    out = answer(await cw(mon, "GetMetricData", MetricDataQueries=[query], **window))
    result = out["MetricDataResults"][0]
    assert result["Id"] == "q1"
    assert result["Values"] == [5.0]
    assert result["StatusCode"] == "Complete"
    hidden = answer(
        await cw(mon, "GetMetricData", MetricDataQueries=[query | {"ReturnData": False}], **window)
    )
    assert hidden["MetricDataResults"] == []
    bad_calls: list[dict[str, Any]] = [
        {"MetricDataQueries": [{"Id": "e1", "Expression": "m1 * 2"}], **window},
        {"MetricDataQueries": [{"Id": "q2"}], **window},
        {
            "MetricDataQueries": [
                query
                | {
                    "MetricStat": {
                        "Metric": {"Namespace": "App", "MetricName": "Latency"},
                        "Stat": "Nope",
                    }
                }
            ],
            **window,
        },
        {"MetricDataQueries": [query], **window, "MaxDatapoints": 0},
        {"MetricDataQueries": [query] * 501, **window},
        {"MetricDataQueries": [fine_query], "StartTime": at - 100_801, "EndTime": at},
    ]
    for body in bad_calls:
        refusal(await cw(mon, "GetMetricData", **body), 400, "InvalidParameterValueException")
    refusal(
        await cw(keys["app"], "GetMetricData", MetricDataQueries=[query], **window),
        403,
        "AccessDeniedException",
    )


async def test_list_metrics_shows_a_key_only_its_namespaces(keys: dict[str, Aws]) -> None:
    mon = keys["all"]
    one = [{"MetricName": "m", "Value": 1.0}]
    answer(await cw(mon, "PutMetricData", Namespace="App", MetricData=one))
    answer(await cw(mon, "PutMetricData", Namespace="app-api", MetricData=one))
    everything = answer(await cw(mon, "ListMetrics"))
    assert sorted(metric["Namespace"] for metric in everything["Metrics"]) == ["App", "app-api"]
    only_app = answer(await cw(keys["app"], "ListMetrics"))
    assert [metric["Namespace"] for metric in only_app["Metrics"]] == ["app-api"]
    refusal(await cw(keys["app"], "ListMetrics", Namespace="App"), 403, "AccessDeniedException")


# Dashboards, insight rules and tags.


async def test_dashboards_are_stored_listed_and_removed_inside_the_prefix(
    keys: dict[str, Aws],
) -> None:
    mon = keys["all"]
    answer(await cw(mon, "PutDashboard", DashboardName="app-main", DashboardBody='{"widgets": []}'))
    answer(await cw(mon, "PutDashboard", DashboardName="other-board", DashboardBody="{}"))
    got = answer(await cw(mon, "GetDashboard", DashboardName="app-main"))
    assert got["DashboardBody"] == '{"widgets": []}'
    entries = answer(await cw(keys["app"], "ListDashboards"))["DashboardEntries"]
    assert [entry["DashboardName"] for entry in entries] == ["app-main"]
    refusal(
        await cw(keys["app"], "PutDashboard", DashboardName="other-board", DashboardBody="{}"),
        403,
        "AccessDeniedException",
    )
    refusal(
        await cw(keys["app"], "GetDashboard", DashboardName="other-board"),
        403,
        "AccessDeniedException",
    )
    refusal(await cw(mon, "GetDashboard", DashboardName="app-none"), 404, "ResourceNotFound")
    answer(await cw(mon, "DeleteDashboards", DashboardNames=["app-main"]))
    refusal(await cw(mon, "GetDashboard", DashboardName="app-main"), 404, "ResourceNotFound")
    refusal(await cw(mon, "DeleteDashboards", DashboardNames=["app-main"]), 404, "ResourceNotFound")
    refusal(
        await cw(mon, "DeleteDashboards", DashboardNames=[f"d{i}" for i in range(101)]),
        400,
        "InvalidParameterValueException",
    )


async def test_insight_rules_are_stored_listed_switched_and_removed(keys: dict[str, Aws]) -> None:
    mon = keys["all"]
    rule = {"RuleState": "ENABLED", "RuleDefinition": "{}"}
    answer(await cw(mon, "PutInsightRule", RuleName="app-rule", **rule))
    answer(await cw(mon, "PutInsightRule", RuleName="other-rule", **rule))
    refusal(
        await cw(
            mon, "PutInsightRule", RuleName="app-rule", RuleState="MAYBE", RuleDefinition="{}"
        ),
        400,
        "InvalidParameterValueException",
    )
    refusal(
        await cw(keys["app"], "PutInsightRule", RuleName="other-rule", **rule),
        403,
        "AccessDeniedException",
    )
    visible = answer(await cw(keys["app"], "DescribeInsightRules"))["InsightRules"]
    assert [item["Name"] for item in visible] == ["app-rule"]
    failed = answer(await cw(mon, "DisableInsightRules", RuleNames=["app-rule", "ghost"]))
    assert [item["FailureResource"] for item in failed["Failures"]] == ["ghost"]
    assert answer(await cw(mon, "EnableInsightRules", RuleNames=["app-rule"]))["Failures"] == []
    gone = answer(await cw(mon, "DeleteInsightRules", RuleNames=["app-rule", "ghost"]))
    assert [item["FailureResource"] for item in gone["Failures"]] == ["ghost"]
    assert [
        item["Name"] for item in answer(await cw(mon, "DescribeInsightRules"))["InsightRules"]
    ] == ["other-rule"]
    report = {"RuleName": "other-rule", "StartTime": 1.0, "EndTime": 2.0, "Period": 60}
    refusal(await cw(mon, "GetInsightRuleReport", **report), 400, "InvalidParameterValueException")


async def test_metric_tags_are_kept_by_the_name_in_their_arn(keys: dict[str, Aws]) -> None:
    mon = keys["all"]
    arn = "arn:aws:cloudwatch:us-east-1:000000000000:alarm:t1"
    answer(await cw(mon, "TagResource", ResourceARN=arn, Tags=[{"Key": "env", "Value": "prod"}]))
    assert answer(await cw(mon, "ListTagsForResource", ResourceARN=arn))["Tags"] == [
        {"Key": "env", "Value": "prod"}
    ]
    answer(await cw(mon, "UntagResource", ResourceARN=arn, TagKeys=["env"]))
    assert answer(await cw(mon, "ListTagsForResource", ResourceARN=arn))["Tags"] == []
    other = "arn:aws:cloudwatch:us-east-1:000000000000:alarm:other"
    refusal(
        await cw(keys["app"], "TagResource", ResourceARN=other, Tags=[{"Key": "a", "Value": "b"}]),
        403,
        "AccessDeniedException",
    )
    refusal(
        await cw(mon, "TagResource", ResourceARN="plain", Tags=[{"Key": "a", "Value": "b"}]),
        400,
        "InvalidParameterValueException",
    )
    too_many = [{"Key": f"k{i}", "Value": "v"} for i in range(51)]
    refusal(
        await cw(mon, "TagResource", ResourceARN=arn, Tags=too_many),
        400,
        "InvalidParameterValueException",
    )


async def test_calls_the_monitor_does_not_build_answer_as_the_service_does(
    keys: dict[str, Aws],
) -> None:
    mon = keys["all"]
    assert answer(await cw(mon, "ListMetricStreams"))["Entries"] == []
    refusal(await cw(mon, "GetMetricStream", Name="s1"), 404, "ResourceNotFound")
    refusal(await cw(mon, "DeleteMetricStream", Name="s1"), 404, "ResourceNotFound")
    refusal(await cw(mon, "StopMetricStreams", Names=["s1"]), 404, "ResourceNotFound")
    stream = {"Name": "s1", "FirehoseArn": "arn:x", "RoleArn": "arn:y", "OutputFormat": "json"}
    refusal(await cw(mon, "PutMetricStream", **stream), 400, "InvalidParameterValueException")
    managed = answer(
        await cw(
            mon,
            "ListManagedInsightRules",
            ResourceARN="arn:aws:cloudwatch:us-east-1:000000000000:alarm:x",
        )
    )
    assert managed["ManagedRules"] == []
    refusal(
        await cw(mon, "GetMetricWidgetImage", MetricWidget="{}"),
        400,
        "InvalidParameterValueException",
    )
    refusal(await cw(mon, "DescribeAnomalyDetectors"), 400, "InvalidParameterValueException")
    refusal(await cw(mon, "PutAnomalyDetector"), 400, "InvalidParameterValueException")
    refusal(await cw(mon, "DeleteAnomalyDetector"), 400, "InvalidParameterValueException")
    managed = [{"TemplateName": "t"}]
    refusal(
        await cw(mon, "PutManagedInsightRules", ManagedRules=managed),
        400,
        "InvalidParameterValueException",
    )
    refusal(
        await cw(mon, "AssociateDatasetKmsKey", DatasetIdentifier="d", KmsKeyArn="arn:x"),
        400,
        "InvalidParameterValueException",
    )
    refusal(
        await cw(mon, "DisassociateDatasetKmsKey", DatasetIdentifier="d"),
        400,
        "InvalidParameterValueException",
    )
    refusal(
        await cw(mon, "GetDataset", DatasetIdentifier="d"), 400, "InvalidParameterValueException"
    )
    refusal(await cw(mon, "StartMetricStreams", Names=["s1"]), 404, "ResourceNotFound")


# Alarms: metric alarms, actions, composite alarms, history and the step.


async def test_a_metric_alarm_is_put_described_and_deleted(keys: dict[str, Aws]) -> None:
    mon = keys["all"]
    dims = [{"Name": "host", "Value": "a"}]
    answer(
        await cw(
            mon, "PutMetricAlarm", **alarm_body("cpu-high", Dimensions=dims, AlarmDescription="d")
        )
    )
    found = answer(await cw(mon, "DescribeAlarms", AlarmNames=["cpu-high"]))["MetricAlarms"]
    assert len(found) == 1
    assert found[0]["Threshold"] == 1.0
    assert found[0]["Dimensions"] == dims
    assert found[0]["StateValue"] == "INSUFFICIENT_DATA"
    same = answer(
        await cw(
            mon, "DescribeAlarmsForMetric", MetricName="Errors", Namespace="App", Dimensions=dims
        )
    )
    assert len(same["MetricAlarms"]) == 1
    assert (
        answer(
            await cw(
                mon,
                "DescribeAlarmsForMetric",
                MetricName="Errors",
                Namespace="App",
                Statistic="Average",
            )
        )["MetricAlarms"]
        == []
    )
    assert (
        answer(
            await cw(
                mon, "DescribeAlarmsForMetric", MetricName="Errors", Namespace="App", Dimensions=[]
            )
        )["MetricAlarms"]
        == []
    )
    answer(await cw(mon, "DeleteAlarms", AlarmNames=["cpu-high"]))
    assert answer(await cw(mon, "DescribeAlarms", AlarmNames=["cpu-high"]))["MetricAlarms"] == []
    refusal(
        await cw(mon, "DeleteAlarms", AlarmNames=[f"a{i}" for i in range(101)]),
        400,
        "InvalidParameterValueException",
    )


async def test_alarm_actions_are_listed_switched_on_and_off(keys: dict[str, Aws]) -> None:
    mon = keys["all"]
    answer(
        await cw(mon, "PutMetricAlarm", **alarm_body("act", AlarmActions=[SNS], OKActions=[SNS]))
    )
    found = answer(await cw(mon, "DescribeAlarms", AlarmNames=["act"]))["MetricAlarms"][0]
    assert found["AlarmActions"] == [SNS]
    assert found["OKActions"] == [SNS]
    answer(await cw(mon, "DisableAlarmActions", AlarmNames=["act"]))
    assert (
        answer(await cw(mon, "DescribeAlarms", AlarmNames=["act"]))["MetricAlarms"][0][
            "ActionsEnabled"
        ]
        is False
    )
    answer(await cw(mon, "EnableAlarmActions", AlarmNames=["act"]))
    assert (
        answer(await cw(mon, "DescribeAlarms", AlarmNames=["act"]))["MetricAlarms"][0][
            "ActionsEnabled"
        ]
        is True
    )
    refusal(await cw(mon, "EnableAlarmActions", AlarmNames=["ghost"]), 404, "ResourceNotFound")


@pytest.mark.parametrize(
    "change",
    [
        {"EvaluationPeriods": 0},
        {"EvaluationPeriods": 1441},
        {"DatapointsToAlarm": 2},
        {"Period": 7},
        {"ComparisonOperator": "LessThanLowerThreshold"},
        {"TreatMissingData": "maybe"},
        {"Metrics": [{"Id": "m1"}]},
        {"EvaluationCriteria": {"PromQLCriteria": {}}},
        {"Statistic": None},
        {"Threshold": None},
        {"Dimensions": [{"Name": "host"}]},
        {"AlarmActions": ["https://example.com/hook"]},
        {"AlarmActions": [SNS] * 6},
    ],
)
async def test_put_metric_alarm_refuses_a_bad_alarm(
    keys: dict[str, Aws], change: dict[str, Any]
) -> None:
    refusal(
        await cw(keys["all"], "PutMetricAlarm", **alarm_body("bad", **change)),
        400,
        "InvalidParameterValueException",
    )


async def test_put_metric_alarm_refuses_a_name_or_namespace_outside_the_prefix(
    keys: dict[str, Aws],
) -> None:
    refusal(
        await cw(keys["app"], "PutMetricAlarm", **alarm_body("cpu")), 403, "AccessDeniedException"
    )
    refusal(
        await cw(keys["app"], "PutMetricAlarm", **alarm_body("app-cpu")),
        403,
        "AccessDeniedException",
    )


async def test_set_state_writes_history_and_describe_filters_by_state(keys: dict[str, Aws]) -> None:
    mon = keys["all"]
    answer(await cw(mon, "PutMetricAlarm", **alarm_body("state-a")))
    answer(
        await cw(
            mon, "SetAlarmState", AlarmName="state-a", StateValue="ALARM", StateReason="manual"
        )
    )
    firing = answer(await cw(mon, "DescribeAlarms", StateValue="ALARM"))["MetricAlarms"]
    assert [alarm["AlarmName"] for alarm in firing] == ["state-a"]
    assert answer(await cw(mon, "DescribeAlarms", StateValue="OK"))["MetricAlarms"] == []
    items = answer(await cw(mon, "DescribeAlarmHistory", AlarmName="state-a"))["AlarmHistoryItems"]
    assert len(items) == 1
    assert items[0]["HistorySummary"] == "Alarm updated from INSUFFICIENT_DATA to ALARM"
    assert items[0]["HistoryItemType"] == "StateUpdate"
    assert (
        answer(
            await cw(mon, "DescribeAlarmHistory", AlarmName="state-a", HistoryItemType="Action")
        )["AlarmHistoryItems"]
        == []
    )
    refusal(
        await cw(mon, "SetAlarmState", AlarmName="state-a", StateValue="RED", StateReason="x"),
        400,
        "InvalidParameterValueException",
    )
    refusal(
        await cw(
            keys["app"], "SetAlarmState", AlarmName="other", StateValue="ALARM", StateReason="x"
        ),
        403,
        "AccessDeniedException",
    )


async def test_history_is_newest_first_unless_asked_oldest_first(keys: dict[str, Aws]) -> None:
    mon = keys["all"]
    answer(await cw(mon, "PutMetricAlarm", **alarm_body("hist-a")))
    for state in ("ALARM", "OK", "ALARM"):
        answer(
            await cw(mon, "SetAlarmState", AlarmName="hist-a", StateValue=state, StateReason="step")
        )
    newest = answer(await cw(mon, "DescribeAlarmHistory", AlarmName="hist-a"))["AlarmHistoryItems"]
    assert len(newest) == 3
    assert newest[0]["HistorySummary"] == "Alarm updated from OK to ALARM"
    oldest = answer(
        await cw(mon, "DescribeAlarmHistory", AlarmName="hist-a", ScanBy="TimestampAscending")
    )["AlarmHistoryItems"]
    assert oldest[0]["HistorySummary"] == "Alarm updated from INSUFFICIENT_DATA to ALARM"


async def test_describe_pages_by_name_and_keeps_a_key_to_its_prefix(keys: dict[str, Aws]) -> None:
    mon = keys["all"]
    for name in ("page-a", "page-b", "page-c", "app-z"):
        answer(await cw(mon, "PutMetricAlarm", **alarm_body(name)))
    first = answer(await cw(mon, "DescribeAlarms", AlarmNamePrefix="page-", MaxRecords=2))
    assert [alarm["AlarmName"] for alarm in first["MetricAlarms"]] == ["page-a", "page-b"]
    assert first["NextToken"] == "page-b"
    second = answer(
        await cw(mon, "DescribeAlarms", AlarmNamePrefix="page-", MaxRecords=2, NextToken="page-b")
    )
    assert [alarm["AlarmName"] for alarm in second["MetricAlarms"]] == ["page-c"]
    assert "NextToken" not in second
    refusal(await cw(mon, "DescribeAlarms", MaxRecords=0), 400, "InvalidParameterValueException")
    refusal(await cw(mon, "DescribeAlarms", MaxRecords=101), 400, "InvalidParameterValueException")
    seen = answer(await cw(keys["app"], "DescribeAlarms"))["MetricAlarms"]
    assert [alarm["AlarmName"] for alarm in seen] == ["app-z"]
    assert (
        answer(await cw(keys["app"], "DescribeAlarms", AlarmNamePrefix="page-"))["MetricAlarms"]
        == []
    )


async def test_composite_alarms_are_put_listed_and_refused_when_bad(keys: dict[str, Aws]) -> None:
    mon = keys["all"]
    answer(await cw(mon, "PutMetricAlarm", **alarm_body("page-a")))
    answer(await cw(mon, "PutMetricAlarm", **alarm_body("page-b")))
    rule = 'ALARM("page-a") OR OK("page-b")'
    answer(await cw(mon, "PutCompositeAlarm", AlarmName="combo", AlarmRule=rule))
    composites = answer(await cw(mon, "DescribeAlarms", AlarmTypes=["CompositeAlarm"]))[
        "CompositeAlarms"
    ]
    assert [alarm["AlarmName"] for alarm in composites] == ["combo"]
    assert composites[0]["AlarmRule"] == rule
    children = answer(await cw(mon, "DescribeAlarms", ChildrenOfAlarmName="combo"))["MetricAlarms"]
    assert [alarm["AlarmName"] for alarm in children] == ["page-a", "page-b"]
    parents = answer(
        await cw(mon, "DescribeAlarms", ParentsOfAlarmName="page-a", AlarmTypes=["CompositeAlarm"])
    )
    assert [alarm["AlarmName"] for alarm in parents["CompositeAlarms"]] == ["combo"]
    refusal(
        await cw(mon, "PutCompositeAlarm", AlarmName="c2", AlarmRule='ALARM("ghost")'),
        404,
        "ResourceNotFound",
    )
    refusal(
        await cw(mon, "PutCompositeAlarm", AlarmName="c3", AlarmRule="ALARM(page-a)"),
        400,
        "InvalidParameterValueException",
    )
    deep = "(" * 41 + 'ALARM("page-a")' + ")" * 41
    refusal(
        await cw(mon, "PutCompositeAlarm", AlarmName="c4", AlarmRule=deep),
        400,
        "InvalidParameterValueException",
    )
    wide = " OR ".join(['ALARM("page-a")'] * 101)
    refusal(
        await cw(mon, "PutCompositeAlarm", AlarmName="c5", AlarmRule=wide),
        400,
        "InvalidParameterValueException",
    )
    refusal(
        await cw(keys["app"], "PutCompositeAlarm", AlarmName="app-c", AlarmRule='ALARM("page-a")'),
        403,
        "AccessDeniedException",
    )


async def test_contributors_and_the_log_alarm_refusal(keys: dict[str, Aws]) -> None:
    mon = keys["all"]
    answer(await cw(mon, "PutMetricAlarm", **alarm_body("page-a")))
    assert (
        answer(await cw(mon, "DescribeAlarmContributors", AlarmName="page-a"))["AlarmContributors"]
        == []
    )
    refusal(await cw(mon, "DescribeAlarmContributors", AlarmName="ghost"), 404, "ResourceNotFound")
    log_alarm = {
        "AlarmName": "log-a",
        "ScheduledQueryConfiguration": {"QueryString": "x"},
        "Threshold": 1,
        "ComparisonOperator": "GreaterThanThreshold",
    }
    refusal(await cw(mon, "PutLogAlarm", **log_alarm), 400, "InvalidParameterValueException")


async def test_the_evaluation_step_moves_an_alarm_by_its_data(
    keys: dict[str, Aws], cloud: FastAPI, cloud_settings: Settings
) -> None:
    mon = keys["all"]
    at = (datetime.now(UTC) - timedelta(seconds=30)).timestamp()
    answer(
        await cw(
            mon,
            "PutMetricData",
            Namespace="App",
            MetricData=[{"MetricName": "Errors", "Value": 5.0, "Timestamp": at}],
        )
    )
    answer(await cw(mon, "PutMetricAlarm", **alarm_body("errors-high")))
    answer(await cw(mon, "PutMetricAlarm", **alarm_body("errors-none", MetricName="Missing")))
    now = datetime.now(UTC)
    region = cloud_settings.cloud_region
    async with cloud.state.sessions.begin() as session:
        high = await amazon_alarms._find_row(session, "errors-high", region)
        none = await amazon_alarms._find_row(session, "errors-none", region)
        assert high is not None
        assert none is not None
        assert (await amazon_alarms.evaluate(session, high, now)).state == State.ALARM
        assert (await amazon_alarms.evaluate(session, none, now)).state == State.INSUFFICIENT_DATA
        # The part's own evaluator, which the alarm loop calls through its table.
        assert (await amazon.evaluate(session, high, now)).state == State.ALARM
