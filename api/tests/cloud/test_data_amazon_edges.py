"""DynamoDB's edge cases through the server's own routes: the request body's framing, unknown and
refused operations, parameter shapes, keys that do not match the schema, index entries for items
that lack the index key, streams written in one transaction, and the TTL sweep meeting a row
that was removed while it was listed."""

from collections.abc import AsyncIterator, Iterator
from datetime import UTC, datetime, timedelta
from typing import Any

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy import delete, update

from app.cloud.auth import add_key
from app.cloud.data import amazon_sweep
from app.cloud.data.amazon_store import Store
from app.cloud.data.settings_amazon import dynamo_settings
from app.cloud.data.tables_amazon import DynamoItem

from .amazon_dynamo_support import JSON, STREAMS, TARGET, call, create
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


async def raw(aws: Aws, operation: str, body: bytes) -> httpx.Response:
    headers = {"x-amz-target": TARGET + operation, "content-type": JSON}
    return await aws.send("POST", "/", body, headers, "dynamodb")


async def test_a_call_with_no_body_is_a_call_with_no_parameters(dyn: Aws) -> None:
    response = await raw(dyn, "DescribeLimits", b"")
    assert response.status_code == 200, response.text
    assert response.json()["TableMaxReadCapacityUnits"] == 40_000


@pytest.mark.parametrize("body", [b"{not json", b"[1, 2]", b'"text"'])
async def test_a_body_that_is_not_a_json_object_is_refused(dyn: Aws, body: bytes) -> None:
    response = await raw(dyn, "ListTables", body)
    assert response.status_code == 400
    assert response.json()["__type"].endswith("SerializationException")


async def test_unknown_and_refused_operations_are_named(dyn: Aws) -> None:
    unknown = await call(dyn, "FrobTable")
    assert unknown.status_code == 400
    assert unknown.json()["__type"].endswith("UnknownOperationException")
    unknown_stream = await call(dyn, "FrobStream", STREAMS)
    assert unknown_stream.json()["__type"].endswith("UnknownOperationException")
    refused = await call(dyn, "CreateGlobalTable", GlobalTableName="g")
    assert refused.status_code == 400
    assert refused.json()["__type"].endswith("ValidationException")


async def test_a_delete_of_a_missing_item_is_a_quiet_success(dyn: Aws) -> None:
    await create(dyn, "dyn-quiet")
    response = await call(dyn, "DeleteItem", TableName="dyn-quiet", Key={"id": {"S": "none"}})
    assert response.status_code == 200, response.text
    again = await call(dyn, "DeleteItem", TableName="dyn-quiet", Key={"id": {"S": "none"}})
    assert again.status_code == 200


async def test_an_index_takes_the_items_that_have_its_key(dyn: Aws) -> None:
    await create(dyn, "dyn-sparse")
    await call(
        dyn, "PutItem", TableName="dyn-sparse", Item={"id": {"S": "with"}, "tag": {"S": "t"}}
    )
    await call(dyn, "PutItem", TableName="dyn-sparse", Item={"id": {"S": "without"}})
    added = await call(
        dyn,
        "UpdateTable",
        TableName="dyn-sparse",
        AttributeDefinitions=[
            {"AttributeName": "id", "AttributeType": "S"},
            {"AttributeName": "tag", "AttributeType": "S"},
        ],
        GlobalSecondaryIndexUpdates=[
            {
                "Create": {
                    "IndexName": "by-tag",
                    "KeySchema": [{"AttributeName": "tag", "KeyType": "HASH"}],
                    "Projection": {"ProjectionType": "INCLUDE", "NonKeyAttributes": ["id"]},
                }
            }
        ],
    )
    assert added.status_code == 200, added.text
    found = await call(
        dyn,
        "Query",
        TableName="dyn-sparse",
        IndexName="by-tag",
        KeyConditionExpression="tag = :t",
        ExpressionAttributeValues={":t": {"S": "t"}},
    )
    assert found.json()["Items"] == [{"id": {"S": "with"}, "tag": {"S": "t"}}]


async def test_a_key_of_another_type_does_not_match_the_schema(dyn: Aws) -> None:
    await create(dyn, "dyn-typed-key")
    response = await call(dyn, "PutItem", TableName="dyn-typed-key", Item={"id": {"N": "1"}})
    assert response.status_code == 400
    assert "Type mismatch for key id" in response.json()["message"]
    missing = await call(dyn, "GetItem", TableName="dyn-typed-key", Key={"other": {"S": "x"}})
    assert missing.status_code == 400


async def test_a_transaction_on_a_stream_table_writes_every_record(dyn: Aws) -> None:
    await create(
        dyn,
        "dyn-tx-stream",
        StreamSpecification={"StreamEnabled": True, "StreamViewType": "KEYS_ONLY"},
    )
    arn = (await call(dyn, "DescribeTable", TableName="dyn-tx-stream")).json()["Table"][
        "LatestStreamArn"
    ]
    response = await call(
        dyn,
        "TransactWriteItems",
        TransactItems=[
            {"Put": {"TableName": "dyn-tx-stream", "Item": {"id": {"S": "a"}}}},
            {"Put": {"TableName": "dyn-tx-stream", "Item": {"id": {"S": "b"}}}},
        ],
    )
    assert response.status_code == 200, response.text
    described = await call(dyn, "DescribeStream", STREAMS, StreamArn=arn)
    shard = described.json()["StreamDescription"]["Shards"][0]["ShardId"]
    iterator = await call(
        dyn,
        "GetShardIterator",
        STREAMS,
        StreamArn=arn,
        ShardId=shard,
        ShardIteratorType="TRIM_HORIZON",
    )
    records = await call(dyn, "GetRecords", STREAMS, ShardIterator=iterator.json()["ShardIterator"])
    shown = records.json()["Records"]
    assert [r["dynamodb"]["Keys"]["id"]["S"] for r in shown] == ["a", "b"]
    assert all("NewImage" not in r["dynamodb"] for r in shown)


@pytest.mark.parametrize(
    ("operation", "params"),
    [
        ("DescribeTable", {"TableName": {"name": "x"}}),
        ("DescribeTable", {"TableName": "ab"}),
        ("DescribeTimeToLive", {"TableName": "x" * 1025}),
        (
            "UpdateContinuousBackups",
            {"TableName": "dyn-shape", "PointInTimeRecoverySpecification": "on"},
        ),
        (
            "TagResource",
            {"ResourceArn": "arn:aws:dynamodb:us-east-1:000000000000:table/dyn-shape", "Tags": "x"},
        ),
        ("DescribeTable", {"TableName": "bad name!"}),
        ("DescribeTable", {"TableName": "arn:aws:dynamodb:us-east-1:999999999999:table/dyn-shape"}),
        ("DescribeTable", {"TableName": "arn:aws:dynamodb:eu-west-1:000000000000:table/dyn-shape"}),
    ],
)
async def test_parameter_shapes_are_checked(
    dyn: Aws, operation: str, params: dict[str, Any]
) -> None:
    await create(dyn, "dyn-shape")
    response = await call(dyn, operation, **params)
    assert response.status_code == 400, response.text
    assert response.json()["__type"].endswith(("ValidationException", "AccessDeniedException"))


async def test_a_stream_listing_takes_a_number_for_its_limit(dyn: Aws) -> None:
    response = await call(dyn, "ListStreams", STREAMS, Limit="5")
    assert response.status_code == 400
    assert "must be an integer" in response.json()["message"]


async def test_a_key_condition_needs_its_partition_key(dyn: Aws) -> None:
    await create(dyn, "dyn-partition", range_name="sk", range_type="N")
    response = await call(
        dyn,
        "Query",
        TableName="dyn-partition",
        KeyConditionExpression="sk = :v",
        ExpressionAttributeValues={":v": {"N": "1"}},
    )
    assert response.status_code == 400
    deeper = await call(
        dyn,
        "Query",
        TableName="dyn-partition",
        KeyConditionExpression="id = :v AND sk.x = :v",
        ExpressionAttributeValues={":v": {"S": "a"}},
    )
    assert deeper.status_code == 400


async def test_a_filter_on_a_function_tests_its_paths(dyn: Aws) -> None:
    await create(dyn, "dyn-fn-filter")
    await call(
        dyn, "PutItem", TableName="dyn-fn-filter", Item={"id": {"S": "p1"}, "tag": {"S": "red"}}
    )
    await call(
        dyn, "PutItem", TableName="dyn-fn-filter", Item={"id": {"S": "p2"}, "tag": {"S": "blue"}}
    )
    response = await call(
        dyn,
        "Scan",
        TableName="dyn-fn-filter",
        FilterExpression="begins_with(tag, :t)",
        ExpressionAttributeValues={":t": {"S": "re"}},
    )
    assert [i["id"]["S"] for i in response.json()["Items"]] == ["p1"]


async def test_a_sweep_meets_a_row_removed_after_it_was_listed(
    dyn: Aws, cloud: FastAPI, monkeypatch: pytest.MonkeyPatch
) -> None:
    await create(dyn, "dyn-raced")
    await call(
        dyn,
        "UpdateTimeToLive",
        TableName="dyn-raced",
        TimeToLiveSpecification={"Enabled": True, "AttributeName": "expires"},
    )
    past = int((datetime.now(UTC) - timedelta(hours=1)).timestamp())
    await call(
        dyn,
        "PutItem",
        TableName="dyn-raced",
        Item={"id": {"S": "old"}, "expires": {"N": str(past)}},
    )
    original = Store.lock_row

    async def racing(self: Store, parts: Any) -> Any:
        await self.session.execute(delete(DynamoItem).where(DynamoItem.hk == parts.hk_text))
        return await original(self, parts)

    monkeypatch.setattr(Store, "lock_row", racing)
    async with cloud.state.sessions.begin() as session:
        deleted = await amazon_sweep.expire_items(session, datetime.now(UTC))
    assert deleted == 0


async def test_a_key_must_not_be_empty_text(dyn: Aws) -> None:
    await create(dyn, "dyn-empty-key")
    response = await call(dyn, "PutItem", TableName="dyn-empty-key", Item={"id": {"S": ""}})
    assert response.status_code == 400
    assert "empty string or binary" in response.json()["message"]


async def test_a_partition_key_larger_than_2048_bytes_is_refused(dyn: Aws) -> None:
    await create(dyn, "dyn-big-hash")
    response = await call(dyn, "PutItem", TableName="dyn-big-hash", Item={"id": {"S": "h" * 2049}})
    assert response.status_code == 400
    assert "2048 bytes" in response.json()["message"]


async def test_a_sort_key_larger_than_1024_bytes_is_refused(dyn: Aws) -> None:
    await create(dyn, "dyn-big-sort", range_name="sk")
    response = await call(
        dyn,
        "PutItem",
        TableName="dyn-big-sort",
        Item={"id": {"S": "h"}, "sk": {"S": "s" * 1025}},
    )
    assert response.status_code == 400
    assert "1024 bytes" in response.json()["message"]


async def test_an_item_without_an_index_key_is_not_indexed(dyn: Aws) -> None:
    await create(dyn, "dyn-late-index")
    await call(
        dyn,
        "UpdateTable",
        TableName="dyn-late-index",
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
                }
            }
        ],
    )
    await call(dyn, "PutItem", TableName="dyn-late-index", Item={"id": {"S": "plain"}})
    await call(
        dyn,
        "PutItem",
        TableName="dyn-late-index",
        Item={"id": {"S": "tagged"}, "tag": {"S": "t"}},
    )
    found = await call(
        dyn,
        "Query",
        TableName="dyn-late-index",
        IndexName="by-tag",
        KeyConditionExpression="tag = :t",
        ExpressionAttributeValues={":t": {"S": "t"}},
    )
    assert [i["id"]["S"] for i in found.json()["Items"]] == ["tagged"]


async def test_calls_are_refused_while_the_service_is_off(
    cloud: FastAPI, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("DYNAMO_ENABLED", "false")
    dynamo_settings.cache_clear()
    try:
        transport = httpx.ASGITransport(cloud)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as http:
            response = await call(Aws(http, "any-key", "any-secret"), "ListTables")
    finally:
        dynamo_settings.cache_clear()
    assert response.status_code == 503
    assert response.json()["__type"].endswith("ServiceUnavailable")


async def test_a_sweep_keeps_a_row_renewed_after_it_was_listed(
    dyn: Aws, cloud: FastAPI, monkeypatch: pytest.MonkeyPatch
) -> None:
    await create(dyn, "dyn-renewed")
    await call(
        dyn,
        "UpdateTimeToLive",
        TableName="dyn-renewed",
        TimeToLiveSpecification={"Enabled": True, "AttributeName": "expires"},
    )
    past = int((datetime.now(UTC) - timedelta(hours=1)).timestamp())
    await call(
        dyn,
        "PutItem",
        TableName="dyn-renewed",
        Item={"id": {"S": "old"}, "expires": {"N": str(past)}},
    )
    future = int((datetime.now(UTC) + timedelta(days=1)).timestamp())
    original = Store.lock_row

    async def renewing(self: Store, parts: Any) -> Any:
        await self.session.execute(
            update(DynamoItem)
            .where(DynamoItem.hk == parts.hk_text)
            .values(attrs={"id": {"S": "old"}, "expires": {"N": str(future)}})
        )
        return await original(self, parts)

    monkeypatch.setattr(Store, "lock_row", renewing)
    async with cloud.state.sessions.begin() as session:
        deleted = await amazon_sweep.expire_items(session, datetime.now(UTC))
    assert deleted == 0
    monkeypatch.undo()
    got = await call(dyn, "GetItem", TableName="dyn-renewed", Key={"id": {"S": "old"}})
    assert got.json()["Item"]["expires"] == {"N": str(future)}
