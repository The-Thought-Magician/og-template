"""DynamoDB over the server's own routes: tables, items, conditions, queries and pages, batches,
transactions with their tokens, indexes, streams, TTL, point-in-time restore, and the refusals.
The background loop is not started; the TTL sweep is run here by hand."""

import json
from collections.abc import AsyncIterator, Iterator
from datetime import UTC, datetime, timedelta
from typing import Any

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy import select

from app.cloud.auth import add_key
from app.cloud.data.amazon_sweep import expire_items
from app.cloud.data.settings_amazon import dynamo_settings
from app.cloud.data.tables_amazon import DynamoItem

from .conftest import SECRET, Aws

TARGET = "DynamoDB_20120810."
STREAMS = "DynamoDBStreams_20120810."
JSON = "application/x-amz-json-1.0"


@pytest.fixture
def dynamo_on(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """The DynamoDB calls are off by default; these tests turn them on."""
    monkeypatch.setenv("DYNAMO_ENABLED", "true")
    dynamo_settings.cache_clear()
    yield
    dynamo_settings.cache_clear()


@pytest.fixture
async def dyn(cloud: FastAPI, dynamo_on: None) -> AsyncIterator[Aws]:
    """A key that may use the tables named dyn-*."""
    async with cloud.state.sessions.begin() as session:
        await add_key(session, SECRET, None, None, "dyn-key", "dyn-key-secret", table_prefix="dyn-")
    transport = httpx.ASGITransport(cloud)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as http:
        yield Aws(http, "dyn-key", "dyn-key-secret")


async def call(aws: Aws, operation: str, target: str = TARGET, **params: Any) -> httpx.Response:
    body = json.dumps(params).encode()
    headers = {"x-amz-target": target + operation, "content-type": JSON}
    return await aws.send("POST", "/", body, headers, "dynamodb")


async def create(
    aws: Aws,
    name: str,
    hash_name: str = "id",
    hash_type: str = "S",
    range_name: str | None = None,
    range_type: str = "S",
    **extra: Any,
) -> dict:
    keys = [{"AttributeName": hash_name, "KeyType": "HASH"}]
    defs = [{"AttributeName": hash_name, "AttributeType": hash_type}]
    if range_name:
        keys.append({"AttributeName": range_name, "KeyType": "RANGE"})
        defs.append({"AttributeName": range_name, "AttributeType": range_type})
    response = await call(
        aws,
        "CreateTable",
        TableName=name,
        KeySchema=keys,
        AttributeDefinitions=defs,
        BillingMode="PAY_PER_REQUEST",
        **extra,
    )
    assert response.status_code == 200, response.text
    return response.json()


async def test_item_round_trip_and_conditions(dyn: Aws) -> None:
    await create(dyn, "dyn-users")
    item = {"id": {"S": "u1"}, "name": {"S": "Ann"}, "age": {"N": "31"}}
    assert (await call(dyn, "PutItem", TableName="dyn-users", Item=item)).status_code == 200
    got = (await call(dyn, "GetItem", TableName="dyn-users", Key={"id": {"S": "u1"}})).json()
    assert got["Item"] == item
    again = await call(
        dyn,
        "PutItem",
        TableName="dyn-users",
        Item=item,
        ConditionExpression="attribute_not_exists(id)",
        ReturnValuesOnConditionCheckFailure="ALL_OLD",
    )
    assert again.status_code == 400
    body = again.json()
    assert body["__type"].endswith("#ConditionalCheckFailedException")
    assert body["Item"] == item


async def test_update_returns_the_new_image(dyn: Aws) -> None:
    await create(dyn, "dyn-counters")
    await call(dyn, "PutItem", TableName="dyn-counters", Item={"id": {"S": "c"}, "n": {"N": "1"}})
    updated = await call(
        dyn,
        "UpdateItem",
        TableName="dyn-counters",
        Key={"id": {"S": "c"}},
        UpdateExpression="ADD n :one SET tag = :t",
        ExpressionAttributeValues={":one": {"N": "2"}, ":t": {"S": "x"}},
        ReturnValues="ALL_NEW",
    )
    assert updated.json()["Attributes"] == {"id": {"S": "c"}, "n": {"N": "3"}, "tag": {"S": "x"}}


async def test_query_pages_in_sort_order(dyn: Aws) -> None:
    await create(dyn, "dyn-events", hash_name="pk", range_name="sk", range_type="N")
    for number in (1, 2, 3, 10, 20):
        await call(
            dyn,
            "PutItem",
            TableName="dyn-events",
            Item={"pk": {"S": "a"}, "sk": {"N": str(number)}},
        )
    seen: list[str] = []
    start: dict | None = None
    for _ in range(5):
        params: dict[str, Any] = {
            "TableName": "dyn-events",
            "Limit": 2,
            "KeyConditionExpression": "pk = :p",
            "ExpressionAttributeValues": {":p": {"S": "a"}},
        }
        if start:
            params["ExclusiveStartKey"] = start
        page = (await call(dyn, "Query", **params)).json()
        seen += [row["sk"]["N"] for row in page["Items"]]
        start = page.get("LastEvaluatedKey")
        if start is None:
            break
    assert seen == ["1", "2", "3", "10", "20"]


async def test_global_index_is_filled_and_queried(dyn: Aws) -> None:
    await create(dyn, "dyn-people")
    await call(
        dyn, "PutItem", TableName="dyn-people", Item={"id": {"S": "p1"}, "city": {"S": "Pune"}}
    )
    update = await call(
        dyn,
        "UpdateTable",
        TableName="dyn-people",
        AttributeDefinitions=[
            {"AttributeName": "id", "AttributeType": "S"},
            {"AttributeName": "city", "AttributeType": "S"},
        ],
        GlobalSecondaryIndexUpdates=[
            {
                "Create": {
                    "IndexName": "by-city",
                    "KeySchema": [{"AttributeName": "city", "KeyType": "HASH"}],
                    "Projection": {"ProjectionType": "ALL"},
                }
            }
        ],
    )
    assert update.status_code == 200, update.text
    found = await call(
        dyn,
        "Query",
        TableName="dyn-people",
        IndexName="by-city",
        KeyConditionExpression="city = :c",
        ExpressionAttributeValues={":c": {"S": "Pune"}},
    )
    assert [row["id"]["S"] for row in found.json()["Items"]] == ["p1"]


async def test_transaction_refuses_as_a_whole_and_tokens_repeat(dyn: Aws) -> None:
    await create(dyn, "dyn-ledger")
    await call(dyn, "PutItem", TableName="dyn-ledger", Item={"id": {"S": "a"}})
    items = [
        {"Put": {"TableName": "dyn-ledger", "Item": {"id": {"S": "b"}}}},
        {
            "ConditionCheck": {
                "TableName": "dyn-ledger",
                "Key": {"id": {"S": "a"}},
                "ConditionExpression": "attribute_not_exists(id)",
            }
        },
    ]
    refused = await call(dyn, "TransactWriteItems", TransactItems=items)
    assert refused.status_code == 400
    reasons = refused.json()["CancellationReasons"]
    assert [reason["Code"] for reason in reasons] == ["None", "ConditionalCheckFailed"]
    missing = await call(dyn, "GetItem", TableName="dyn-ledger", Key={"id": {"S": "b"}})
    assert "Item" not in missing.json()
    good = [{"Put": {"TableName": "dyn-ledger", "Item": {"id": {"S": "c"}}}}]
    first = await call(dyn, "TransactWriteItems", TransactItems=good, ClientRequestToken="tok-1")
    again = await call(dyn, "TransactWriteItems", TransactItems=good, ClientRequestToken="tok-1")
    assert first.status_code == again.status_code == 200
    other = await call(
        dyn,
        "TransactWriteItems",
        TransactItems=[{"Put": {"TableName": "dyn-ledger", "Item": {"id": {"S": "d"}}}}],
        ClientRequestToken="tok-1",
    )
    assert other.json()["__type"].endswith("#IdempotentParameterMismatchException")


async def test_batches_and_list_tables_by_prefix(dyn: Aws) -> None:
    await create(dyn, "dyn-batch")
    write = await call(
        dyn,
        "BatchWriteItem",
        RequestItems={
            "dyn-batch": [
                {"PutRequest": {"Item": {"id": {"S": "x"}}}},
                {"PutRequest": {"Item": {"id": {"S": "y"}}}},
            ]
        },
    )
    assert write.status_code == 200
    read = await call(
        dyn,
        "BatchGetItem",
        RequestItems={"dyn-batch": {"Keys": [{"id": {"S": "x"}}, {"id": {"S": "z"}}]}},
    )
    assert [row["id"]["S"] for row in read.json()["Responses"]["dyn-batch"]] == ["x"]
    names = (await call(dyn, "ListTables")).json()["TableNames"]
    assert names == ["dyn-batch"]
    denied = await call(dyn, "DescribeTable", TableName="other-table")
    assert denied.json()["__type"].endswith("#AccessDeniedException")


async def test_streams_carry_the_change(dyn: Aws) -> None:
    created = await create(
        dyn, "dyn-feed", StreamSpecification={"StreamEnabled": True, "StreamViewType": "NEW_IMAGE"}
    )
    arn = created["TableDescription"]["LatestStreamArn"]
    await call(dyn, "PutItem", TableName="dyn-feed", Item={"id": {"S": "s1"}})
    iterator = (
        await call(
            dyn,
            "GetShardIterator",
            STREAMS,
            StreamArn=arn,
            ShardId=(await call(dyn, "DescribeStream", STREAMS, StreamArn=arn)).json()[
                "StreamDescription"
            ]["Shards"][0]["ShardId"],
            ShardIteratorType="TRIM_HORIZON",
        )
    ).json()["ShardIterator"]
    records = (await call(dyn, "GetRecords", STREAMS, ShardIterator=iterator)).json()
    assert [r["eventName"] for r in records["Records"]] == ["INSERT"]
    assert records["Records"][0]["dynamodb"]["NewImage"] == {"id": {"S": "s1"}}


async def test_ttl_sweep_removes_due_items(dyn: Aws, cloud: FastAPI) -> None:
    await create(dyn, "dyn-sessions")
    await call(
        dyn,
        "UpdateTimeToLive",
        TableName="dyn-sessions",
        TimeToLiveSpecification={"Enabled": True, "AttributeName": "expires"},
    )
    past = datetime.now(UTC) - timedelta(days=1)
    await call(
        dyn,
        "PutItem",
        TableName="dyn-sessions",
        Item={"id": {"S": "old"}, "expires": {"N": str(int(past.timestamp()))}},
    )
    async with cloud.state.sessions.begin() as session:
        assert await expire_items(session, datetime.now(UTC)) == 1
        left = await session.execute(select(DynamoItem.hk))
        assert list(left.scalars()) == []


async def test_partiql_insert_and_select(dyn: Aws) -> None:
    await create(dyn, "dyn-notes")
    insert = await call(
        dyn,
        "ExecuteStatement",
        Statement="INSERT INTO \"dyn-notes\" VALUE {'id': ?, 'text': 'hello'}",
        Parameters=[{"S": "n1"}],
    )
    assert insert.status_code == 200, insert.text
    select = await call(
        dyn,
        "ExecuteStatement",
        Statement='SELECT * FROM "dyn-notes" WHERE id = ?',
        Parameters=[{"S": "n1"}],
    )
    assert select.json()["Items"] == [{"id": {"S": "n1"}, "text": {"S": "hello"}}]


async def test_refusals_say_what_is_missing(dyn: Aws) -> None:
    await create(dyn, "dyn-plain")
    exported = await call(
        dyn,
        "ExportTableToPointInTime",
        TableArn="arn:aws:dynamodb:us-east-1:000000000000:table/dyn-plain",
        S3Bucket="exports-1",
    )
    assert exported.status_code == 400
    assert "file folder" in exported.json()["message"]
    unknown = await call(dyn, "NoSuchOperation")
    assert unknown.json()["__type"].endswith("#UnknownOperationException")


async def test_a_call_without_a_signature_is_refused(cloud: FastAPI) -> None:
    transport = httpx.ASGITransport(cloud)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as http:
        response = await http.post(
            "/",
            content=b"{}",
            headers={"x-amz-target": TARGET + "ListTables", "content-type": JSON},
        )
    assert response.status_code >= 400


async def test_warm_throughput_is_kept_and_shown(dyn: Aws) -> None:
    warm = {"ReadUnitsPerSecond": 12000, "WriteUnitsPerSecond": 4000}
    await create(dyn, "dyn-warm", WarmThroughput=warm)
    described = (await call(dyn, "DescribeTable", TableName="dyn-warm")).json()["Table"]
    assert described["WarmThroughput"] == warm | {"Status": "ACTIVE"}
    small = {"ReadUnitsPerSecond": 2, "WriteUnitsPerSecond": 3}
    assert (
        await call(dyn, "UpdateTable", TableName="dyn-warm", WarmThroughput=small)
    ).status_code == 200
    again = (await call(dyn, "DescribeTable", TableName="dyn-warm")).json()["Table"]
    assert again["WarmThroughput"] == small | {"Status": "ACTIVE"}
    bad = {"ReadUnitsPerSecond": 0, "WriteUnitsPerSecond": 3}
    refused = await call(dyn, "UpdateTable", TableName="dyn-warm", WarmThroughput=bad)
    assert refused.status_code == 400
    assert refused.json()["__type"].endswith("#ValidationException")
    plain = await create(dyn, "dyn-cold")
    assert "WarmThroughput" not in plain["TableDescription"]
