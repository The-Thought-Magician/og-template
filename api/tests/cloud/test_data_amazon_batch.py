"""DynamoDB BatchGetItem and BatchWriteItem through the server's own routes: the request limits, the
keys and writes they hold, the projections and the unprocessed keys when the byte budget runs out,
and the capacity they report."""

from collections.abc import AsyncIterator, Iterator
from typing import Any

import httpx
import pytest
from fastapi import FastAPI

from app.cloud.auth import add_key
from app.cloud.data import amazon_batch as batch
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


async def seed(aws: Aws) -> None:
    for name in ("dyn-batch-a", "dyn-batch-b"):
        await create(aws, name)
    for name in ("dyn-batch-a", "dyn-batch-b"):
        for word in ("x", "y", "z"):
            response = await call(
                aws,
                "PutItem",
                TableName=name,
                Item={"id": {"S": word}, "v": {"S": f"{name}-{word}"}},
            )
            assert response.status_code == 200, response.text


async def get(aws: Aws, request: Any, **extra: Any) -> httpx.Response:
    return await call(aws, "BatchGetItem", RequestItems=request, **extra)


async def write(aws: Aws, request: Any, **extra: Any) -> httpx.Response:
    return await call(aws, "BatchWriteItem", RequestItems=request, **extra)


async def test_batch_get_reads_across_tables(dyn: Aws) -> None:
    await seed(dyn)
    response = await get(
        dyn,
        {
            "dyn-batch-a": {"Keys": [{"id": {"S": "x"}}, {"id": {"S": "nope"}}]},
            "dyn-batch-b": {"Keys": [{"id": {"S": "z"}}]},
        },
        ReturnConsumedCapacity="TOTAL",
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["Responses"]["dyn-batch-a"] == [{"id": {"S": "x"}, "v": {"S": "dyn-batch-a-x"}}]
    assert body["Responses"]["dyn-batch-b"] == [{"id": {"S": "z"}, "v": {"S": "dyn-batch-b-z"}}]
    assert body["UnprocessedKeys"] == {}
    names = {entry["TableName"] for entry in body["ConsumedCapacity"]}
    assert names == {"dyn-batch-a", "dyn-batch-b"}


async def test_batch_get_projects_and_keeps_its_options(dyn: Aws) -> None:
    await seed(dyn)
    response = await get(
        dyn,
        {
            "dyn-batch-a": {
                "Keys": [{"id": {"S": "y"}}],
                "ProjectionExpression": "#v",
                "ExpressionAttributeNames": {"#v": "v"},
                "ConsistentRead": True,
            }
        },
    )
    assert response.json()["Responses"]["dyn-batch-a"] == [{"v": {"S": "dyn-batch-a-y"}}]
    assert "ConsumedCapacity" not in response.json()


async def test_batch_get_with_the_legacy_projection(dyn: Aws) -> None:
    await seed(dyn)
    response = await get(
        dyn,
        {"dyn-batch-b": {"Keys": [{"id": {"S": "x"}}], "AttributesToGet": ["id"]}},
    )
    assert response.json()["Responses"]["dyn-batch-b"] == [{"id": {"S": "x"}}]


async def test_batch_get_returns_what_the_budget_allows_and_no_more(
    dyn: Aws, monkeypatch: pytest.MonkeyPatch
) -> None:
    await seed(dyn)
    monkeypatch.setattr(batch, "MAX_BATCH_BYTES", 20)
    response = await get(
        dyn,
        {
            "dyn-batch-a": {
                "Keys": [{"id": {"S": "x"}}, {"id": {"S": "y"}}, {"id": {"S": "z"}}],
                "ProjectionExpression": "#v",
                "ExpressionAttributeNames": {"#v": "v"},
            }
        },
        ReturnConsumedCapacity="INDEXES",
    )
    body = response.json()
    assert [i["v"]["S"] for i in body["Responses"]["dyn-batch-a"]] == ["dyn-batch-a-x"]
    left = body["UnprocessedKeys"]["dyn-batch-a"]
    assert left["Keys"] == [{"id": {"S": "y"}}, {"id": {"S": "z"}}]
    assert left["ProjectionExpression"] == "#v"
    assert left["ExpressionAttributeNames"] == {"#v": "v"}


@pytest.mark.parametrize(
    "request_items",
    [
        {"dyn-batch-a": "not an object"},
        {"dyn-batch-a": {"Keys": []}},
        {"dyn-batch-a": {}},
        {"dyn-batch-a": {"Keys": ["not an object"]}},
        {"dyn-batch-a": {"Keys": [{"id": {"S": "x"}}, {"id": {"S": "x"}}]}},
        {"dyn-batch-a": {"Keys": [{"other": {"S": "x"}}]}},
        {"dyn-batch-a": {"Keys": [{"id": {"S": "x"}}] * 101}},
    ],
)
async def test_batch_get_refuses_bad_requests(dyn: Aws, request_items: dict[str, Any]) -> None:
    await seed(dyn)
    response = await get(dyn, request_items)
    assert response.status_code == 400, response.text
    assert response.json()["__type"].endswith("ValidationException")


async def test_batch_get_refuses_more_than_a_hundred_keys_in_all(dyn: Aws) -> None:
    await seed(dyn)
    first = [{"id": {"S": f"a{n}"}} for n in range(60)]
    second = [{"id": {"S": f"b{n}"}} for n in range(60)]
    response = await get(
        dyn,
        {"dyn-batch-a": {"Keys": first}, "dyn-batch-b": {"Keys": second}},
    )
    assert response.status_code == 400
    assert "Too many items requested" in response.json()["message"]


async def test_batch_get_needs_a_request_and_known_tables(dyn: Aws) -> None:
    missing = await call(dyn, "BatchGetItem")
    assert missing.status_code == 400
    empty = await get(dyn, {})
    assert empty.status_code == 400
    unknown = await get(dyn, {"dyn-missing": {"Keys": [{"id": {"S": "x"}}]}})
    assert unknown.json()["__type"].endswith("ResourceNotFoundException")


async def test_batch_write_puts_and_deletes_across_tables(dyn: Aws) -> None:
    await seed(dyn)
    response = await write(
        dyn,
        {
            "dyn-batch-a": [
                {"PutRequest": {"Item": {"id": {"S": "w"}, "v": {"S": "new"}}}},
                {"DeleteRequest": {"Key": {"id": {"S": "x"}}}},
            ],
            "dyn-batch-b": [{"DeleteRequest": {"Key": {"id": {"S": "y"}}}}],
        },
        ReturnConsumedCapacity="TOTAL",
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["UnprocessedItems"] == {}
    assert {entry["TableName"] for entry in body["ConsumedCapacity"]} == {
        "dyn-batch-a",
        "dyn-batch-b",
    }
    found = await call(dyn, "Scan", TableName="dyn-batch-a", ConsistentRead=True)
    assert sorted(i["id"]["S"] for i in found.json()["Items"]) == ["w", "y", "z"]
    gone = await call(dyn, "GetItem", TableName="dyn-batch-b", Key={"id": {"S": "y"}})
    assert "Item" not in gone.json()


@pytest.mark.parametrize(
    "requests",
    [
        "not a list",
        [],
        [{"DeleteRequest": {"Key": {"id": {"S": "x"}}}}] * 26,
    ],
)
async def test_batch_write_refuses_bad_table_lists(dyn: Aws, requests: Any) -> None:
    await seed(dyn)
    response = await write(dyn, {"dyn-batch-a": requests})
    assert response.status_code == 400, response.text


@pytest.mark.parametrize(
    "entry",
    [
        "not an object",
        {"PutRequest": {"Item": {"id": {"S": "w"}}}, "DeleteRequest": {"Key": {"id": {"S": "w"}}}},
        "PutRequestText",
        {"PutRequest": "not an object"},
        {"PutRequest": {"Item": {"nokey": {"S": "w"}}}},
        {"DeleteRequest": {}},
        {"UpdateRequest": {"Key": {"id": {"S": "w"}}}},
    ],
)
async def test_batch_write_refuses_bad_requests(dyn: Aws, entry: Any) -> None:
    await seed(dyn)
    response = await write(dyn, {"dyn-batch-a": [entry]})
    assert response.status_code == 400, response.text


async def test_batch_write_refuses_a_key_written_twice(dyn: Aws) -> None:
    await seed(dyn)
    response = await write(
        dyn,
        {
            "dyn-batch-a": [
                {"DeleteRequest": {"Key": {"id": {"S": "x"}}}},
                {"PutRequest": {"Item": {"id": {"S": "x"}, "v": {"S": "again"}}}},
            ]
        },
    )
    assert response.status_code == 400
    assert "duplicates" in response.json()["message"]


async def test_batch_write_stops_at_twenty_five_writes_in_all(dyn: Aws) -> None:
    await seed(dyn)
    first = [{"DeleteRequest": {"Key": {"id": {"S": f"a{n}"}}}} for n in range(20)]
    second = [{"DeleteRequest": {"Key": {"id": {"S": f"b{n}"}}}} for n in range(10)]
    response = await write(dyn, {"dyn-batch-a": first, "dyn-batch-b": second})
    assert response.status_code == 400
    assert "Too many items requested" in response.json()["message"]


async def test_batch_write_needs_a_request(dyn: Aws) -> None:
    missing = await call(dyn, "BatchWriteItem")
    assert missing.status_code == 400
    unknown = await write(
        dyn,
        {"dyn-missing": [{"DeleteRequest": {"Key": {"id": {"S": "x"}}}}]},
    )
    assert unknown.json()["__type"].endswith("ResourceNotFoundException")
