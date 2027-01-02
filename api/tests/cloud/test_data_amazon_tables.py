"""DynamoDB table calls through the server's own routes: creating a table with its options and
limits, describing it, changing it (billing, classes, streams, protection and indexes), deleting
it, and listing the tables a key may use."""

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


async def ok(aws: Aws, operation: str, **params: Any) -> dict[str, Any]:
    response = await call(aws, operation, **params)
    assert response.status_code == 200, response.text
    return response.json()


async def refused(aws: Aws, operation: str, code: str, **params: Any) -> dict[str, Any]:
    response = await call(aws, operation, **params)
    assert response.status_code == 400, response.text
    assert response.json()["__type"].endswith(code), response.text
    return response.json()


async def test_create_takes_the_optional_settings(dyn: Aws) -> None:
    made = await ok(
        dyn,
        "CreateTable",
        TableName="dyn-options",
        KeySchema=[{"AttributeName": "id", "KeyType": "HASH"}],
        AttributeDefinitions=[{"AttributeName": "id", "AttributeType": "S"}],
        BillingMode="PAY_PER_REQUEST",
        OnDemandThroughput={"MaxReadRequestUnits": 50},
        WarmThroughput={"ReadUnitsPerSecond": 12, "WriteUnitsPerSecond": 6},
        SSESpecification={"Enabled": True},
        TableClass="STANDARD_INFREQUENT_ACCESS",
        DeletionProtectionEnabled=True,
        Tags=[{"Key": "team", "Value": "ops"}],
    )
    table = made["TableDescription"]
    assert table["OnDemandThroughput"] == {"MaxReadRequestUnits": 50}
    assert table["WarmThroughput"] == {
        "ReadUnitsPerSecond": 12,
        "WriteUnitsPerSecond": 6,
        "Status": "ACTIVE",
    }
    assert table["SSEDescription"] == {"Status": "ENABLED", "SSEType": "AES256"}
    assert table["TableClassSummary"] == {"TableClass": "STANDARD_INFREQUENT_ACCESS"}
    assert table["DeletionProtectionEnabled"] is True
    assert table["BillingModeSummary"] == {"BillingMode": "PAY_PER_REQUEST"}


async def test_create_with_a_local_index_and_provisioned_global_index(dyn: Aws) -> None:
    made = await ok(
        dyn,
        "CreateTable",
        TableName="dyn-indexes",
        KeySchema=[
            {"AttributeName": "pk", "KeyType": "HASH"},
            {"AttributeName": "sk", "KeyType": "RANGE"},
        ],
        AttributeDefinitions=[
            {"AttributeName": "pk", "AttributeType": "S"},
            {"AttributeName": "sk", "AttributeType": "S"},
            {"AttributeName": "tag", "AttributeType": "S"},
            {"AttributeName": "rank", "AttributeType": "N"},
        ],
        BillingMode="PROVISIONED",
        ProvisionedThroughput={"ReadCapacityUnits": 5, "WriteCapacityUnits": 5},
        GlobalSecondaryIndexes=[
            {
                "IndexName": "by-tag",
                "KeySchema": [{"AttributeName": "tag", "KeyType": "HASH"}],
                "Projection": {"ProjectionType": "INCLUDE", "NonKeyAttributes": ["rank"]},
                "ProvisionedThroughput": {"ReadCapacityUnits": 2, "WriteCapacityUnits": 3},
            }
        ],
        LocalSecondaryIndexes=[
            {
                "IndexName": "by-rank",
                "KeySchema": [
                    {"AttributeName": "pk", "KeyType": "HASH"},
                    {"AttributeName": "rank", "KeyType": "RANGE"},
                ],
                "Projection": {"ProjectionType": "ALL"},
            }
        ],
    )
    table = made["TableDescription"]
    global_index = table["GlobalSecondaryIndexes"][0]
    assert global_index["IndexName"] == "by-tag"
    assert global_index["ProvisionedThroughput"]["WriteCapacityUnits"] == 3
    assert global_index["IndexArn"].endswith("/index/by-tag")
    assert table["LocalSecondaryIndexes"][0]["IndexName"] == "by-rank"
    described = await ok(dyn, "DescribeTable", TableName="dyn-indexes")
    assert described["Table"]["GlobalSecondaryIndexes"][0]["ItemCount"] == 0


@pytest.mark.parametrize(
    "params",
    [
        {"BillingMode": "PROVISIONED"},
        {
            "BillingMode": "PAY_PER_REQUEST",
            "ProvisionedThroughput": {"ReadCapacityUnits": 1, "WriteCapacityUnits": 1},
        },
        {"BillingMode": "RESERVED"},
        {"TableClass": "GLACIER"},
        {"WarmThroughput": "fast"},
        {"WarmThroughput": {"ReadUnitsPerSecond": 0, "WriteUnitsPerSecond": 1}},
        {"WarmThroughput": {"ReadUnitsPerSecond": True, "WriteUnitsPerSecond": 1}},
        {"SSESpecification": {"SSEType": "KMS", "KMSMasterKeyId": "key"}},
        {"StreamSpecification": {"StreamEnabled": True}},
    ],
)
async def test_create_refuses_bad_options(dyn: Aws, params: dict[str, Any]) -> None:
    body: dict[str, Any] = {
        "TableName": "dyn-bad-options",
        "KeySchema": [{"AttributeName": "id", "KeyType": "HASH"}],
        "AttributeDefinitions": [{"AttributeName": "id", "AttributeType": "S"}],
        "BillingMode": "PAY_PER_REQUEST",
    }
    body |= params
    response = await call(dyn, "CreateTable", **body)
    assert response.status_code == 400, response.text


async def test_create_of_an_existing_table_is_in_use(dyn: Aws) -> None:
    await create(dyn, "dyn-twice")
    await refused(
        dyn,
        "CreateTable",
        "ResourceInUseException",
        TableName="dyn-twice",
        KeySchema=[{"AttributeName": "id", "KeyType": "HASH"}],
        AttributeDefinitions=[{"AttributeName": "id", "AttributeType": "S"}],
        BillingMode="PAY_PER_REQUEST",
    )


async def test_create_stops_at_the_table_limit(dyn: Aws, monkeypatch: pytest.MonkeyPatch) -> None:
    await create(dyn, "dyn-first")
    monkeypatch.setenv("DYNAMO_MAX_TABLES", "1")
    dynamo_settings.cache_clear()
    try:
        await refused(
            dyn,
            "CreateTable",
            "LimitExceededException",
            TableName="dyn-second",
            KeySchema=[{"AttributeName": "id", "KeyType": "HASH"}],
            AttributeDefinitions=[{"AttributeName": "id", "AttributeType": "S"}],
            BillingMode="PAY_PER_REQUEST",
        )
    finally:
        dynamo_settings.cache_clear()


async def test_update_changes_the_billing_and_the_class(dyn: Aws) -> None:
    await create(dyn, "dyn-change")
    changed = await ok(
        dyn,
        "UpdateTable",
        TableName="dyn-change",
        BillingMode="PROVISIONED",
        ProvisionedThroughput={"ReadCapacityUnits": 7, "WriteCapacityUnits": 8},
        TableClass="STANDARD_INFREQUENT_ACCESS",
        OnDemandThroughput={"MaxWriteRequestUnits": 9},
        WarmThroughput={"ReadUnitsPerSecond": 3, "WriteUnitsPerSecond": 4},
        SSESpecification={"Enabled": True},
    )
    table = changed["TableDescription"]
    assert "BillingModeSummary" not in table
    assert table["ProvisionedThroughput"]["ReadCapacityUnits"] == 7
    assert table["TableClassSummary"]["TableClass"] == "STANDARD_INFREQUENT_ACCESS"
    assert table["OnDemandThroughput"] == {"MaxWriteRequestUnits": 9}
    assert table["WarmThroughput"]["Status"] == "ACTIVE"
    assert table["SSEDescription"]["Status"] == "ENABLED"


async def test_update_refuses_bad_values(dyn: Aws) -> None:
    await create(dyn, "dyn-bad-change")
    await refused(
        dyn,
        "UpdateTable",
        "ValidationException",
        TableName="dyn-bad-change",
        BillingMode="RESERVED",
    )
    await refused(
        dyn, "UpdateTable", "ValidationException", TableName="dyn-bad-change", TableClass="COLD"
    )
    await refused(
        dyn, "UpdateTable", "ValidationException", TableName="dyn-bad-change", WarmThroughput="fast"
    )


async def test_deletion_protection_blocks_the_delete(dyn: Aws) -> None:
    await create(dyn, "dyn-guarded", DeletionProtectionEnabled=True)
    await refused(dyn, "DeleteTable", "ValidationException", TableName="dyn-guarded")
    await ok(dyn, "UpdateTable", TableName="dyn-guarded", DeletionProtectionEnabled=False)
    deleted = await ok(dyn, "DeleteTable", TableName="dyn-guarded")
    assert deleted["TableDescription"]["TableStatus"] == "DELETING"
    await refused(dyn, "DescribeTable", "ResourceNotFoundException", TableName="dyn-guarded")


async def test_stream_can_be_turned_on_and_off(dyn: Aws) -> None:
    created = await create(dyn, "dyn-stream-switch")
    assert "LatestStreamArn" not in created["TableDescription"]
    turned_on = await ok(
        dyn,
        "UpdateTable",
        TableName="dyn-stream-switch",
        StreamSpecification={"StreamEnabled": True, "StreamViewType": "KEYS_ONLY"},
    )
    first_label = turned_on["TableDescription"]["LatestStreamLabel"]
    assert turned_on["TableDescription"]["StreamSpecification"]["StreamViewType"] == "KEYS_ONLY"
    await refused(
        dyn,
        "UpdateTable",
        "ValidationException",
        TableName="dyn-stream-switch",
        StreamSpecification={"StreamEnabled": True, "StreamViewType": "NEW_IMAGE"},
    )
    off = await ok(
        dyn,
        "UpdateTable",
        TableName="dyn-stream-switch",
        StreamSpecification={"StreamEnabled": False},
    )
    assert off["TableDescription"]["StreamSpecification"]["StreamEnabled"] is False
    on_again = await ok(
        dyn,
        "UpdateTable",
        TableName="dyn-stream-switch",
        StreamSpecification={"StreamEnabled": True, "StreamViewType": "NEW_IMAGE"},
    )
    assert on_again["TableDescription"]["LatestStreamLabel"] > first_label


async def test_attribute_definitions_can_be_replaced(dyn: Aws) -> None:
    await create(dyn, "dyn-attrs")
    changed = await ok(
        dyn,
        "UpdateTable",
        TableName="dyn-attrs",
        AttributeDefinitions=[
            {"AttributeName": "id", "AttributeType": "S"},
            {"AttributeName": "extra", "AttributeType": "N"},
        ],
    )
    names = {a["AttributeName"] for a in changed["TableDescription"]["AttributeDefinitions"]}
    assert names == {"id", "extra"}


async def test_global_indexes_are_created_updated_and_deleted(dyn: Aws) -> None:
    await create(dyn, "dyn-gsi")
    for number in range(3):
        await call(
            dyn,
            "PutItem",
            TableName="dyn-gsi",
            Item={"id": {"S": f"g{number}"}, "tag": {"S": "red" if number else "blue"}},
        )
    await ok(
        dyn,
        "UpdateTable",
        TableName="dyn-gsi",
        AttributeDefinitions=[
            {"AttributeName": "id", "AttributeType": "S"},
            {"AttributeName": "tag", "AttributeType": "S"},
        ],
        GlobalSecondaryIndexUpdates=[
            {
                "Create": {
                    "IndexName": "by-tag",
                    "KeySchema": [{"AttributeName": "tag", "KeyType": "HASH"}],
                    "Projection": {"ProjectionType": "ALL"},
                    "ProvisionedThroughput": {"ReadCapacityUnits": 1, "WriteCapacityUnits": 1},
                }
            }
        ],
    )
    found = await ok(
        dyn,
        "Query",
        TableName="dyn-gsi",
        IndexName="by-tag",
        KeyConditionExpression="tag = :t",
        ExpressionAttributeValues={":t": {"S": "red"}},
    )
    assert found["Count"] == 2

    await ok(
        dyn,
        "UpdateTable",
        TableName="dyn-gsi",
        GlobalSecondaryIndexUpdates=[
            {
                "Update": {
                    "IndexName": "by-tag",
                    "ProvisionedThroughput": {"ReadCapacityUnits": 4, "WriteCapacityUnits": 5},
                }
            }
        ],
    )
    described = await ok(dyn, "DescribeTable", TableName="dyn-gsi")
    index = described["Table"]["GlobalSecondaryIndexes"][0]
    assert index["ProvisionedThroughput"]["ReadCapacityUnits"] == 4

    await ok(
        dyn,
        "UpdateTable",
        TableName="dyn-gsi",
        GlobalSecondaryIndexUpdates=[{"Delete": {"IndexName": "by-tag"}}],
    )
    after = await ok(dyn, "DescribeTable", TableName="dyn-gsi")
    assert "GlobalSecondaryIndexes" not in after["Table"]


@pytest.mark.parametrize(
    "actions",
    [
        [
            {
                "Create": {
                    "IndexName": "by-x",
                    "KeySchema": [{"AttributeName": "nope", "KeyType": "HASH"}],
                    "Projection": {"ProjectionType": "ALL"},
                }
            }
        ],
        [{"Create": "not an object"}],
        [
            {
                "Update": {
                    "IndexName": "missing-index",
                    "ProvisionedThroughput": {"ReadCapacityUnits": 1, "WriteCapacityUnits": 1},
                }
            }
        ],
        [{"Update": {"IndexName": "by-tag"}}],
        [{"Update": "by-tag"}],
        [{"Delete": "by-tag"}],
        [{"Delete": {"IndexName": "missing-index"}}],
        [{"Rename": {"IndexName": "by-tag"}}],
        [{"Create": {"IndexName": "by-tag"}, "Delete": {"IndexName": "by-tag"}}],
        ["Create"],
    ],
)
async def test_index_actions_refuse_bad_input(dyn: Aws, actions: list[Any]) -> None:
    await create(dyn, "dyn-gsi-bad")
    await ok(
        dyn,
        "UpdateTable",
        TableName="dyn-gsi-bad",
        AttributeDefinitions=[
            {"AttributeName": "id", "AttributeType": "S"},
            {"AttributeName": "tag", "AttributeType": "S"},
        ],
        GlobalSecondaryIndexUpdates=[
            {
                "Create": {
                    "IndexName": "by-tag",
                    "KeySchema": [{"AttributeName": "tag", "KeyType": "HASH"}],
                    "Projection": {"ProjectionType": "ALL"},
                    "ProvisionedThroughput": {"ReadCapacityUnits": 1, "WriteCapacityUnits": 1},
                }
            }
        ],
    )
    response = await call(
        dyn, "UpdateTable", TableName="dyn-gsi-bad", GlobalSecondaryIndexUpdates=actions
    )
    assert response.status_code == 400, response.text


async def test_creating_an_index_that_exists_is_in_use(dyn: Aws) -> None:
    await create(dyn, "dyn-gsi-dup")
    index = {
        "IndexName": "by-id",
        "KeySchema": [{"AttributeName": "id", "KeyType": "HASH"}],
        "Projection": {"ProjectionType": "KEYS_ONLY"},
    }
    await ok(
        dyn, "UpdateTable", TableName="dyn-gsi-dup", GlobalSecondaryIndexUpdates=[{"Create": index}]
    )
    await refused(
        dyn,
        "UpdateTable",
        "ResourceInUseException",
        TableName="dyn-gsi-dup",
        GlobalSecondaryIndexUpdates=[{"Create": index}],
    )


async def test_an_index_action_on_a_missing_table_is_not_found(dyn: Aws) -> None:
    await refused(
        dyn,
        "UpdateTable",
        "ResourceNotFoundException",
        TableName="dyn-absent",
        GlobalSecondaryIndexUpdates=[{"Delete": {"IndexName": "by-tag"}}],
    )


async def test_update_of_a_stream_and_a_protection_flag_type_checks(dyn: Aws) -> None:
    await create(dyn, "dyn-typed")
    await refused(
        dyn,
        "UpdateTable",
        "ValidationException",
        TableName="dyn-typed",
        DeletionProtectionEnabled="yes",
    )
    await refused(
        dyn,
        "UpdateTable",
        "ValidationException",
        TableName="dyn-typed",
        StreamSpecification={"StreamEnabled": "yes"},
    )


async def test_list_tables_pages_by_name(dyn: Aws) -> None:
    for name in ("dyn-alpha", "dyn-beta", "dyn-gamma"):
        await create(dyn, name)
    first = await ok(dyn, "ListTables", Limit=2)
    assert first["TableNames"] == ["dyn-alpha", "dyn-beta"]
    assert first["LastEvaluatedTableName"] == "dyn-beta"
    rest = await ok(dyn, "ListTables", ExclusiveStartTableName="dyn-beta")
    assert rest["TableNames"] == ["dyn-gamma"]
    assert "LastEvaluatedTableName" not in rest


@pytest.mark.parametrize("params", [{"Limit": 0}, {"Limit": 101}, {"Limit": True}])
async def test_list_tables_refuses_a_bad_limit(dyn: Aws, params: dict[str, Any]) -> None:
    response = await call(dyn, "ListTables", **params)
    assert response.status_code == 400


async def test_list_tables_of_a_key_with_no_prefix_is_empty(
    cloud: FastAPI, dynamo_on: None
) -> None:
    async with cloud.state.sessions.begin() as session:
        await add_key(session, SECRET, None, None, "bare-key", "bare-key-secret")
    transport = httpx.ASGITransport(cloud)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as http:
        bare = Aws(http, "bare-key", "bare-key-secret")
        assert (await ok(bare, "ListTables")) == {"TableNames": []}


def base_table(**changes: Any) -> dict[str, Any]:
    """A CreateTable body that is valid, with the changes made to it."""
    body: dict[str, Any] = {
        "TableName": "dyn-shape-check",
        "KeySchema": [{"AttributeName": "id", "KeyType": "HASH"}],
        "AttributeDefinitions": [{"AttributeName": "id", "AttributeType": "S"}],
        "BillingMode": "PAY_PER_REQUEST",
    }
    body |= changes
    return body


GLOBAL = {
    "IndexName": "by-tag",
    "KeySchema": [{"AttributeName": "tag", "KeyType": "HASH"}],
    "Projection": {"ProjectionType": "ALL"},
}


@pytest.mark.parametrize(
    "changes",
    [
        {"AttributeDefinitions": ["id"]},
        {"AttributeDefinitions": [{"AttributeName": "id", "AttributeType": "Z"}]},
        {
            "AttributeDefinitions": [
                {"AttributeName": "id", "AttributeType": "S"},
                {"AttributeName": "id", "AttributeType": "N"},
            ]
        },
        {"KeySchema": []},
        {"KeySchema": [{"AttributeName": "id", "KeyType": "HASH"}] * 3},
        {"KeySchema": ["id"]},
        {"KeySchema": [{"AttributeName": "id", "KeyType": "SORT"}]},
        {
            "KeySchema": [
                {"AttributeName": "id", "KeyType": "RANGE"},
                {"AttributeName": "id", "KeyType": "HASH"},
            ],
            "AttributeDefinitions": [{"AttributeName": "id", "AttributeType": "S"}],
        },
        {"GlobalSecondaryIndexes": "by-tag"},
        {"GlobalSecondaryIndexes": ["by-tag"]},
        {
            "GlobalSecondaryIndexes": [GLOBAL | {"Projection": {"ProjectionType": "SOME"}}],
            "AttributeDefinitions": [
                {"AttributeName": "id", "AttributeType": "S"},
                {"AttributeName": "tag", "AttributeType": "S"},
            ],
        },
        {
            "GlobalSecondaryIndexes": [GLOBAL | {"Projection": {"ProjectionType": "INCLUDE"}}],
            "AttributeDefinitions": [
                {"AttributeName": "id", "AttributeType": "S"},
                {"AttributeName": "tag", "AttributeType": "S"},
            ],
        },
        {
            "GlobalSecondaryIndexes": [
                GLOBAL | {"Projection": {"ProjectionType": "KEYS_ONLY", "NonKeyAttributes": ["x"]}}
            ],
            "AttributeDefinitions": [
                {"AttributeName": "id", "AttributeType": "S"},
                {"AttributeName": "tag", "AttributeType": "S"},
            ],
        },
        {
            "GlobalSecondaryIndexes": [
                GLOBAL | {"ProvisionedThroughput": {"ReadCapacityUnits": 0}}
            ],
            "AttributeDefinitions": [
                {"AttributeName": "id", "AttributeType": "S"},
                {"AttributeName": "tag", "AttributeType": "S"},
            ],
        },
        {
            "GlobalSecondaryIndexes": [GLOBAL, GLOBAL],
            "AttributeDefinitions": [
                {"AttributeName": "id", "AttributeType": "S"},
                {"AttributeName": "tag", "AttributeType": "S"},
            ],
        },
        {
            "GlobalSecondaryIndexes": [GLOBAL | {"IndexName": f"index-{n:02d}"} for n in range(21)],
            "AttributeDefinitions": [
                {"AttributeName": "id", "AttributeType": "S"},
                {"AttributeName": "tag", "AttributeType": "S"},
            ],
        },
        {
            "LocalSecondaryIndexes": [
                {
                    "IndexName": "by-id",
                    "KeySchema": [{"AttributeName": "id", "KeyType": "HASH"}],
                    "Projection": {"ProjectionType": "ALL"},
                }
            ]
        },
        {
            "LocalSecondaryIndexes": [
                {
                    "IndexName": "by-tag",
                    "KeySchema": [
                        {"AttributeName": "tag", "KeyType": "HASH"},
                        {"AttributeName": "n", "KeyType": "RANGE"},
                    ],
                    "Projection": {"ProjectionType": "ALL"},
                }
            ],
            "AttributeDefinitions": [
                {"AttributeName": "id", "AttributeType": "S"},
                {"AttributeName": "tag", "AttributeType": "S"},
                {"AttributeName": "n", "AttributeType": "N"},
            ],
        },
        {
            "BillingMode": "PROVISIONED",
            "ProvisionedThroughput": {"ReadCapacityUnits": 0, "WriteCapacityUnits": 1},
        },
        {"BillingMode": "PROVISIONED", "ProvisionedThroughput": "five"},
    ],
)
async def test_create_refuses_bad_table_shapes(dyn: Aws, changes: dict[str, Any]) -> None:
    response = await call(dyn, "CreateTable", **base_table(**changes))
    assert response.status_code == 400, response.text
    assert response.json()["__type"].endswith("ValidationException")


@pytest.mark.parametrize(
    "extra",
    [
        {"VectorIndexes": []},
        {"ReplicaUpdates": []},
        {"MultiRegionConsistency": "EVENTUAL"},
        {"WarmThroughputOverride": {"ReadUnitsPerSecond": 1}},
        {"StreamSpecification": {"StreamViewType": "NEW_IMAGE"}},
        {"StreamSpecification": {"StreamEnabled": True, "StreamViewType": "LOUD"}},
        {
            "AttributeDefinitions": [
                {"AttributeName": "id", "AttributeType": "S"},
                {"AttributeName": "unused", "AttributeType": "S"},
            ]
        },
    ],
)
async def test_create_refuses_unbuilt_and_unused_settings(dyn: Aws, extra: dict[str, Any]) -> None:
    response = await call(dyn, "CreateTable", **base_table(**extra))
    assert response.status_code == 400, response.text
