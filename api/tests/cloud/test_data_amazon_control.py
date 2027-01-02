"""DynamoDB table settings and account calls through the server's own routes: time to live, point in
time recovery settings, tags, resource policies, limits, endpoints, and the describe and list calls
for features this server does not hold."""

from collections.abc import AsyncIterator, Iterator
from typing import Any

import httpx
import pytest
from fastapi import FastAPI

from app.cloud.auth import add_key
from app.cloud.data.settings_amazon import dynamo_settings

from .amazon_dynamo_support import call, create
from .conftest import SECRET, Aws


@pytest.fixture
def dynamo_on(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    monkeypatch.setenv("DYNAMO_ENABLED", "true")
    dynamo_settings.cache_clear()
    yield
    dynamo_settings.cache_clear()


@pytest.fixture
async def dyn(cloud: FastAPI, dynamo_on: None) -> AsyncIterator[Aws]:
    async with cloud.state.sessions.begin() as session:
        await add_key(session, SECRET, None, None, "dyn-key", "dyn-key-secret", table_prefix="dyn-")
    transport = httpx.ASGITransport(cloud)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as http:
        yield Aws(http, "dyn-key", "dyn-key-secret")


def arn_of(name: str) -> str:
    return f"arn:aws:dynamodb:us-east-1:000000000000:table/{name}"


async def ok(aws: Aws, operation: str, **params: Any) -> dict[str, Any]:
    response = await call(aws, operation, **params)
    assert response.status_code == 200, response.text
    return response.json()


async def refused(aws: Aws, operation: str, code: str, **params: Any) -> None:
    response = await call(aws, operation, **params)
    assert response.status_code == 400, response.text
    assert response.json()["__type"].endswith(code), response.text


async def test_time_to_live_is_set_and_described(dyn: Aws) -> None:
    await create(dyn, "dyn-ttl")
    described = await ok(dyn, "DescribeTimeToLive", TableName="dyn-ttl")
    assert described == {"TimeToLiveDescription": {"TimeToLiveStatus": "DISABLED"}}
    set_on = await ok(
        dyn,
        "UpdateTimeToLive",
        TableName="dyn-ttl",
        TimeToLiveSpecification={"Enabled": True, "AttributeName": "expires"},
    )
    assert set_on["TimeToLiveSpecification"] == {"Enabled": True, "AttributeName": "expires"}
    described = await ok(dyn, "DescribeTimeToLive", TableName="dyn-ttl")
    assert described["TimeToLiveDescription"] == {
        "TimeToLiveStatus": "ENABLED",
        "AttributeName": "expires",
    }


async def test_time_to_live_switches_off_only_on_its_attribute(dyn: Aws) -> None:
    await create(dyn, "dyn-ttl-off")
    await ok(
        dyn,
        "UpdateTimeToLive",
        TableName="dyn-ttl-off",
        TimeToLiveSpecification={"Enabled": True, "AttributeName": "expires"},
    )
    await refused(
        dyn,
        "UpdateTimeToLive",
        "ValidationException",
        TableName="dyn-ttl-off",
        TimeToLiveSpecification={"Enabled": False, "AttributeName": "other"},
    )
    await ok(
        dyn,
        "UpdateTimeToLive",
        TableName="dyn-ttl-off",
        TimeToLiveSpecification={"Enabled": False, "AttributeName": "expires"},
    )
    described = await ok(dyn, "DescribeTimeToLive", TableName="dyn-ttl-off")
    assert described["TimeToLiveDescription"]["TimeToLiveStatus"] == "DISABLED"


async def test_time_to_live_needs_its_flag(dyn: Aws) -> None:
    await create(dyn, "dyn-ttl-flag")
    await refused(
        dyn,
        "UpdateTimeToLive",
        "ValidationException",
        TableName="dyn-ttl-flag",
        TimeToLiveSpecification={"AttributeName": "expires"},
    )


async def test_point_in_time_recovery_is_switched_on_and_off(dyn: Aws) -> None:
    await create(dyn, "dyn-pitr-switch")
    before = await ok(dyn, "DescribeContinuousBackups", TableName="dyn-pitr-switch")
    assert before["ContinuousBackupsDescription"]["ContinuousBackupsStatus"] == "DISABLED"
    on = await ok(
        dyn,
        "UpdateContinuousBackups",
        TableName="dyn-pitr-switch",
        PointInTimeRecoverySpecification={
            "PointInTimeRecoveryEnabled": True,
            "RecoveryPeriodInDays": 10,
        },
    )
    point = on["ContinuousBackupsDescription"]["PointInTimeRecoveryDescription"]
    assert point["PointInTimeRecoveryStatus"] == "ENABLED"
    assert point["RecoveryPeriodInDays"] == 10
    assert point["EarliestRestorableDateTime"] > 0 and "LatestRestorableDateTime" in point
    again = await ok(
        dyn,
        "UpdateContinuousBackups",
        TableName="dyn-pitr-switch",
        PointInTimeRecoverySpecification={"PointInTimeRecoveryEnabled": True},
    )
    assert again["ContinuousBackupsDescription"]["ContinuousBackupsStatus"] == "ENABLED"
    off = await ok(
        dyn,
        "UpdateContinuousBackups",
        TableName="dyn-pitr-switch",
        PointInTimeRecoverySpecification={"PointInTimeRecoveryEnabled": False},
    )
    off_point = off["ContinuousBackupsDescription"]["PointInTimeRecoveryDescription"]
    assert off_point == {"PointInTimeRecoveryStatus": "DISABLED", "RecoveryPeriodInDays": 10}
    off_again = await ok(
        dyn,
        "UpdateContinuousBackups",
        TableName="dyn-pitr-switch",
        PointInTimeRecoverySpecification={"PointInTimeRecoveryEnabled": False},
    )
    assert off_again["ContinuousBackupsDescription"]["ContinuousBackupsStatus"] == "DISABLED"


@pytest.mark.parametrize(
    "spec",
    [
        {"RecoveryPeriodInDays": 5},
        {"PointInTimeRecoveryEnabled": True, "RecoveryPeriodInDays": 0},
        {"PointInTimeRecoveryEnabled": True, "RecoveryPeriodInDays": 36},
        {"PointInTimeRecoveryEnabled": "yes"},
    ],
)
async def test_point_in_time_recovery_refuses_bad_settings(dyn: Aws, spec: dict[str, Any]) -> None:
    await create(dyn, "dyn-pitr-bad")
    await refused(
        dyn,
        "UpdateContinuousBackups",
        "ValidationException",
        TableName="dyn-pitr-bad",
        PointInTimeRecoverySpecification=spec,
    )


async def test_point_in_time_recovery_needs_a_specification(dyn: Aws) -> None:
    await create(dyn, "dyn-pitr-none")
    await refused(dyn, "UpdateContinuousBackups", "ValidationException", TableName="dyn-pitr-none")


async def test_point_in_time_recovery_keeps_changes_while_on(dyn: Aws) -> None:
    await create(dyn, "dyn-pitr-days")
    await ok(
        dyn,
        "UpdateContinuousBackups",
        TableName="dyn-pitr-days",
        PointInTimeRecoverySpecification={
            "PointInTimeRecoveryEnabled": True,
            "RecoveryPeriodInDays": 3,
        },
    )
    described = await ok(dyn, "DescribeContinuousBackups", TableName="dyn-pitr-days")
    point = described["ContinuousBackupsDescription"]["PointInTimeRecoveryDescription"]
    assert point["RecoveryPeriodInDays"] == 3


async def test_tags_are_added_listed_and_removed(dyn: Aws) -> None:
    await create(dyn, "dyn-tags")
    arn = arn_of("dyn-tags")
    await ok(
        dyn,
        "TagResource",
        ResourceArn=arn,
        Tags=[{"Key": "team", "Value": "ops"}, {"Key": "empty", "Value": ""}],
    )
    await ok(dyn, "TagResource", ResourceArn=arn, Tags=[{"Key": "team", "Value": "data"}])
    listed = await ok(dyn, "ListTagsOfResource", ResourceArn=arn)
    assert sorted((t["Key"], t["Value"]) for t in listed["Tags"]) == [
        ("empty", ""),
        ("team", "data"),
    ]
    await ok(dyn, "UntagResource", ResourceArn=arn, TagKeys=["empty"])
    listed = await ok(dyn, "ListTagsOfResource", ResourceArn=arn)
    assert listed["Tags"] == [{"Key": "team", "Value": "data"}]


async def test_tags_have_a_limit_and_need_their_parts(dyn: Aws) -> None:
    await create(dyn, "dyn-tag-limit")
    arn = arn_of("dyn-tag-limit")
    too_many = [{"Key": f"k{i}", "Value": "v"} for i in range(51)]
    await refused(dyn, "TagResource", "ValidationException", ResourceArn=arn, Tags=too_many)
    await refused(dyn, "TagResource", "ValidationException", ResourceArn=arn, Tags=[])
    await refused(dyn, "TagResource", "ValidationException", ResourceArn=arn, Tags=[{"Value": "v"}])
    await refused(dyn, "TagResource", "ValidationException", ResourceArn=arn, Tags=[{"Key": "k"}])
    await refused(dyn, "UntagResource", "ValidationException", ResourceArn=arn)


async def test_a_full_tag_set_refuses_one_more(dyn: Aws) -> None:
    await create(dyn, "dyn-tag-full")
    arn = arn_of("dyn-tag-full")
    first = [{"Key": f"k{i}", "Value": "v"} for i in range(50)]
    await ok(dyn, "TagResource", ResourceArn=arn, Tags=first)
    await refused(
        dyn,
        "TagResource",
        "LimitExceededException",
        ResourceArn=arn,
        Tags=[{"Key": "x", "Value": "v"}],
    )


async def test_resource_policy_is_put_read_and_deleted(dyn: Aws) -> None:
    await create(dyn, "dyn-policy")
    arn = arn_of("dyn-policy")
    await refused(dyn, "GetResourcePolicy", "PolicyNotFoundException", ResourceArn=arn)
    await refused(dyn, "DeleteResourcePolicy", "PolicyNotFoundException", ResourceArn=arn)
    put = await ok(dyn, "PutResourcePolicy", ResourceArn=arn, Policy='{"Version":"2012-10-17"}')
    revision = put["RevisionId"]
    got = await ok(dyn, "GetResourcePolicy", ResourceArn=arn)
    assert got == {"Policy": '{"Version":"2012-10-17"}', "RevisionId": revision}
    await refused(
        dyn,
        "PutResourcePolicy",
        "ValidationException",
        ResourceArn=arn,
        Policy="{}",
        ExpectedRevisionId="stale",
    )
    replaced = await ok(
        dyn,
        "PutResourcePolicy",
        ResourceArn=arn,
        Policy="{}",
        ExpectedRevisionId=revision,
    )
    assert replaced["RevisionId"] != revision
    await refused(
        dyn,
        "DeleteResourcePolicy",
        "ValidationException",
        ResourceArn=arn,
        ExpectedRevisionId=revision,
    )
    await ok(
        dyn, "DeleteResourcePolicy", ResourceArn=arn, ExpectedRevisionId=replaced["RevisionId"]
    )
    await refused(dyn, "GetResourcePolicy", "PolicyNotFoundException", ResourceArn=arn)


async def test_account_limits_and_endpoints(dyn: Aws) -> None:
    limits = await ok(dyn, "DescribeLimits")
    assert limits["TableMaxWriteCapacityUnits"] == 40_000
    endpoints = await ok(dyn, "DescribeEndpoints")
    assert endpoints["Endpoints"][0]["CachePeriodInMinutes"] == 1440
    assert endpoints["Endpoints"][0]["Address"]


async def test_contributor_insights_and_scaling_describe_the_table(dyn: Aws) -> None:
    await create(dyn, "dyn-insights")
    insights = await ok(dyn, "DescribeContributorInsights", TableName="dyn-insights")
    assert insights == {
        "TableName": "dyn-insights",
        "ContributorInsightsStatus": "DISABLED",
        "ContributorInsightsRuleList": [],
    }
    listed = await ok(dyn, "ListContributorInsights", TableName="dyn-insights")
    assert listed == {"ContributorInsightsSummaries": []}
    everything = await ok(dyn, "ListContributorInsights")
    assert everything == {"ContributorInsightsSummaries": []}
    scaling = await ok(dyn, "DescribeTableReplicaAutoScaling", TableName="dyn-insights")
    assert scaling["TableAutoScalingDescription"]["Replicas"] == []
    kinesis = await ok(dyn, "DescribeKinesisStreamingDestination", TableName="dyn-insights")
    assert kinesis == {"TableName": "dyn-insights", "KinesisDataStreamDestinations": []}


async def test_describe_of_a_missing_table_is_not_found(dyn: Aws) -> None:
    await refused(
        dyn, "DescribeContributorInsights", "ResourceNotFoundException", TableName="dyn-no"
    )
    await refused(dyn, "ListContributorInsights", "ResourceNotFoundException", TableName="dyn-no")
    await refused(
        dyn, "DescribeTableReplicaAutoScaling", "ResourceNotFoundException", TableName="dyn-no"
    )
    await refused(
        dyn, "DescribeKinesisStreamingDestination", "ResourceNotFoundException", TableName="dyn-no"
    )


async def test_global_tables_and_bulk_operations_are_not_held(dyn: Aws) -> None:
    await refused(dyn, "DescribeGlobalTable", "GlobalTableNotFoundException", GlobalTableName="g")
    listed = await ok(dyn, "ListGlobalTables")
    assert listed == {"GlobalTables": []}
    await refused(
        dyn,
        "DescribeBulkOperation",
        "ResourceNotFoundException",
        BulkOperationArn="arn:aws:dynamodb:us-east-1:000000000000:bulk/1234567890abcdef",
    )
    await refused(
        dyn,
        "CancelBulkOperation",
        "ResourceNotFoundException",
        BulkOperationArn="arn:aws:dynamodb:us-east-1:000000000000:bulk/1234567890abcdef",
    )
    await refused(dyn, "DescribeBulkOperation", "ValidationException")
    bulk = await ok(dyn, "ListBulkOperations")
    assert bulk == {"BulkOperationSummaries": []}
