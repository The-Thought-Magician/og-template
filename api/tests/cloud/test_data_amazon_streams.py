"""DynamoDB Streams through the server's own routes: listing streams, describing one, the shard
iterators and the records they read, with the trimmed and expired cases."""

from collections.abc import AsyncIterator, Iterator
from datetime import UTC, datetime, timedelta
from typing import Any

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy import delete, select, update

from app.cloud.auth import add_key
from app.cloud.data.settings_amazon import dynamo_settings
from app.cloud.data.tables_amazon import DynamoStream, DynamoStreamRecord

from .amazon_dynamo_support import STREAMS, call, create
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


@pytest.fixture
async def other(cloud: FastAPI, dynamo_on: None) -> AsyncIterator[Aws]:
    async with cloud.state.sessions.begin() as session:
        await add_key(
            session, SECRET, None, None, "other-key", "other-key-secret", table_prefix="other-"
        )
    transport = httpx.ASGITransport(cloud)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as http:
        yield Aws(http, "other-key", "other-key-secret")


async def streamed(aws: Aws, name: str, view: str = "NEW_IMAGE") -> str:
    made = await create(
        aws, name, StreamSpecification={"StreamEnabled": True, "StreamViewType": view}
    )
    return made["TableDescription"]["LatestStreamArn"]


async def shard_of(aws: Aws, arn: str) -> str:
    described = await call(aws, "DescribeStream", STREAMS, StreamArn=arn)
    assert described.status_code == 200, described.text
    return described.json()["StreamDescription"]["Shards"][0]["ShardId"]


async def iterator(aws: Aws, arn: str, kind: str, **extra: Any) -> httpx.Response:
    return await call(
        aws,
        "GetShardIterator",
        STREAMS,
        StreamArn=arn,
        ShardId=await shard_of(aws, arn),
        ShardIteratorType=kind,
        **extra,
    )


async def records(aws: Aws, token: str, **extra: Any) -> dict[str, Any]:
    response = await call(aws, "GetRecords", STREAMS, ShardIterator=token, **extra)
    assert response.status_code == 200, response.text
    return response.json()


async def put(aws: Aws, name: str, item_id: str) -> None:
    response = await call(aws, "PutItem", TableName=name, Item={"id": {"S": item_id}})
    assert response.status_code == 200, response.text


async def test_list_streams_pages_and_filters(dyn: Aws, other: Aws) -> None:
    first = await streamed(dyn, "dyn-feed-a")
    second = await streamed(dyn, "dyn-feed-b")
    await streamed(other, "other-feed")
    listed = await call(dyn, "ListStreams", STREAMS)
    assert [s["StreamArn"] for s in listed.json()["Streams"]] == [first, second]
    page = await call(dyn, "ListStreams", STREAMS, Limit=1)
    body = page.json()
    assert [s["TableName"] for s in body["Streams"]] == ["dyn-feed-a"]
    assert body["LastEvaluatedStreamArn"] == first
    rest = await call(dyn, "ListStreams", STREAMS, ExclusiveStartStreamArn=first)
    assert [s["StreamArn"] for s in rest.json()["Streams"]] == [second]
    only = await call(dyn, "ListStreams", STREAMS, TableName="dyn-feed-b")
    assert [s["TableName"] for s in only.json()["Streams"]] == ["dyn-feed-b"]
    bad_limit = await call(dyn, "ListStreams", STREAMS, Limit=0)
    assert bad_limit.status_code == 400


async def test_list_streams_refuses_a_start_from_another_prefix(dyn: Aws, other: Aws) -> None:
    await streamed(dyn, "dyn-feed-c")
    foreign = await streamed(other, "other-feed-c")
    response = await call(dyn, "ListStreams", STREAMS, ExclusiveStartStreamArn=foreign)
    assert response.status_code == 400
    assert response.json()["__type"].endswith("AccessDeniedException")


async def test_list_streams_of_a_key_without_a_prefix_is_empty(
    cloud: FastAPI, dynamo_on: None
) -> None:
    async with cloud.state.sessions.begin() as session:
        await add_key(session, SECRET, None, None, "bare-key", "bare-key-secret")
    transport = httpx.ASGITransport(cloud)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as http:
        bare = Aws(http, "bare-key", "bare-key-secret")
        response = await call(bare, "ListStreams", STREAMS)
    assert response.json() == {"Streams": []}


async def test_describe_stream_shows_its_state(dyn: Aws) -> None:
    arn = await streamed(dyn, "dyn-described", view="NEW_AND_OLD_IMAGES")
    described = await call(dyn, "DescribeStream", STREAMS, StreamArn=arn)
    description = described.json()["StreamDescription"]
    assert description["StreamStatus"] == "ENABLED"
    assert description["StreamViewType"] == "NEW_AND_OLD_IMAGES"
    assert description["TableName"] == "dyn-described"
    shard = description["Shards"][0]
    assert shard["SequenceNumberRange"]["StartingSequenceNumber"] == "0" * 21
    await call(
        dyn,
        "UpdateTable",
        TableName="dyn-described",
        StreamSpecification={"StreamEnabled": False},
    )
    after = await call(dyn, "DescribeStream", STREAMS, StreamArn=arn)
    assert after.json()["StreamDescription"]["StreamStatus"] == "DISABLED"


async def test_describe_stream_refuses_a_bad_or_unknown_arn(dyn: Aws, other: Aws) -> None:
    arn = await streamed(dyn, "dyn-checked")
    not_arn = await call(
        dyn,
        "DescribeStream",
        STREAMS,
        StreamArn="arn:aws:s3:::bucket-name/table/x/stream/2024-01-01T00:00",
    )
    assert not_arn.status_code == 400
    assert "stream ARN is not valid" in not_arn.json()["message"]
    unknown = await call(
        dyn,
        "DescribeStream",
        STREAMS,
        StreamArn=arn.rsplit("/", 1)[0] + "/2000-01-01T00:00:00.000",
    )
    assert unknown.status_code == 400
    assert unknown.json()["__type"].endswith("ResourceNotFoundException")
    denied = await call(other, "DescribeStream", STREAMS, StreamArn=arn)
    assert denied.status_code == 400
    assert denied.json()["__type"].endswith("AccessDeniedException")


async def test_shard_iterators_start_where_they_are_asked(dyn: Aws) -> None:
    arn = await streamed(dyn, "dyn-iters")
    for item_id in ("a", "b", "c"):
        await put(dyn, "dyn-iters", item_id)
    latest = await records(dyn, (await iterator(dyn, arn, "LATEST")).json()["ShardIterator"])
    assert latest["Records"] == []
    await put(dyn, "dyn-iters", "d")
    fresh = await records(dyn, latest["NextShardIterator"])
    assert [r["dynamodb"]["Keys"]["id"]["S"] for r in fresh["Records"]] == ["d"]

    everything = await records(
        dyn, (await iterator(dyn, arn, "TRIM_HORIZON")).json()["ShardIterator"]
    )
    assert len(everything["Records"]) == 4
    sequence = everything["Records"][1]["dynamodb"]["SequenceNumber"]
    at = await records(
        dyn,
        (await iterator(dyn, arn, "AT_SEQUENCE_NUMBER", SequenceNumber=sequence)).json()[
            "ShardIterator"
        ],
        Limit=1,
    )
    assert at["Records"][0]["dynamodb"]["SequenceNumber"] == sequence
    after = await records(
        dyn,
        (await iterator(dyn, arn, "AFTER_SEQUENCE_NUMBER", SequenceNumber=sequence)).json()[
            "ShardIterator"
        ],
    )
    assert after["Records"][0]["dynamodb"]["SequenceNumber"] > sequence


async def test_timestamp_iterators_read_from_that_time(dyn: Aws) -> None:
    arn = await streamed(dyn, "dyn-clock")
    await put(dyn, "dyn-clock", "early")
    later = (datetime.now(UTC) + timedelta(hours=1)).timestamp()
    none_after = await records(
        dyn,
        (await iterator(dyn, arn, "AT_TIMESTAMP", Timestamp=later)).json()["ShardIterator"],
    )
    assert none_after["Records"] == []
    from_the_start = await records(
        dyn,
        (await iterator(dyn, arn, "AT_TIMESTAMP", Timestamp=0)).json()["ShardIterator"],
    )
    assert [r["dynamodb"]["Keys"]["id"]["S"] for r in from_the_start["Records"]] == ["early"]
    bad = await iterator(dyn, arn, "AT_TIMESTAMP", Timestamp="soon")
    assert bad.status_code == 400


@pytest.mark.parametrize(
    "params",
    [
        {"ShardIteratorType": "SOMETIMES"},
        {"ShardIteratorType": "AT_SEQUENCE_NUMBER"},
        {"ShardIteratorType": "AT_SEQUENCE_NUMBER", "SequenceNumber": "1x"},
        {"ShardIteratorType": "AFTER_SEQUENCE_NUMBER", "SequenceNumber": "-4"},
    ],
)
async def test_bad_iterator_requests_are_refused(dyn: Aws, params: dict[str, Any]) -> None:
    arn = await streamed(dyn, "dyn-bad-iter")
    shard = await shard_of(dyn, arn)
    response = await call(dyn, "GetShardIterator", STREAMS, StreamArn=arn, ShardId=shard, **params)
    assert response.status_code == 400, response.text


async def test_a_shard_that_is_not_the_streams_is_not_found(dyn: Aws) -> None:
    arn = await streamed(dyn, "dyn-shard")
    response = await call(
        dyn,
        "GetShardIterator",
        STREAMS,
        StreamArn=arn,
        ShardId="shardId-00000000000000000000-99999999",
        ShardIteratorType="LATEST",
    )
    assert response.status_code == 400
    assert response.json()["__type"].endswith("ResourceNotFoundException")


async def test_records_are_paged_and_shaped(dyn: Aws) -> None:
    arn = await streamed(dyn, "dyn-paged", view="OLD_IMAGE")
    for item_id in ("a", "b", "c"):
        await put(dyn, "dyn-paged", item_id)
    await call(dyn, "DeleteItem", TableName="dyn-paged", Key={"id": {"S": "a"}})
    token = (await iterator(dyn, arn, "TRIM_HORIZON")).json()["ShardIterator"]
    first = await records(dyn, token, Limit=2)
    assert [r["eventName"] for r in first["Records"]] == ["INSERT", "INSERT"]
    assert first["Records"][0]["dynamodb"]["StreamViewType"] == "OLD_IMAGE"
    assert "NewImage" not in first["Records"][0]["dynamodb"]
    second = await records(dyn, first["NextShardIterator"], Limit=5)
    assert [r["eventName"] for r in second["Records"]] == ["INSERT", "REMOVE"]
    removed = second["Records"][1]["dynamodb"]
    assert removed["OldImage"] == {"id": {"S": "a"}}
    assert "NewImage" not in removed
    assert removed["Keys"] == {"id": {"S": "a"}}
    bad_limit = await call(dyn, "GetRecords", STREAMS, ShardIterator=token, Limit=0)
    assert bad_limit.status_code == 400


async def test_a_service_made_change_names_its_service(dyn: Aws, cloud: FastAPI) -> None:
    arn = await streamed(dyn, "dyn-service")
    await put(dyn, "dyn-service", "svc")
    async with cloud.state.sessions.begin() as session:
        await session.execute(update(DynamoStreamRecord).values(service=True))
    token = (await iterator(dyn, arn, "TRIM_HORIZON")).json()["ShardIterator"]
    got = await records(dyn, token)
    identity = got["Records"][0]["userIdentity"]
    assert identity == {"Type": "Service", "PrincipalId": "dynamodb.amazonaws.com"}


async def test_an_expired_iterator_is_refused(dyn: Aws) -> None:
    response = await call(dyn, "GetRecords", STREAMS, ShardIterator="not-an-iterator-token")
    assert response.status_code == 400
    assert response.json()["__type"].endswith("ExpiredIteratorException")


async def test_an_iterator_of_a_deleted_stream_is_not_found(dyn: Aws, cloud: FastAPI) -> None:
    arn = await streamed(dyn, "dyn-gone")
    token = (await iterator(dyn, arn, "TRIM_HORIZON")).json()["ShardIterator"]
    async with cloud.state.sessions.begin() as session:
        await session.execute(delete(DynamoStreamRecord))
        await session.execute(delete(DynamoStream))
    response = await call(dyn, "GetRecords", STREAMS, ShardIterator=token)
    assert response.status_code == 400
    assert response.json()["__type"].endswith("ResourceNotFoundException")


async def test_an_iterator_of_another_prefix_is_not_found(dyn: Aws, other: Aws) -> None:
    arn = await streamed(dyn, "dyn-private")
    token = (await iterator(dyn, arn, "TRIM_HORIZON")).json()["ShardIterator"]
    response = await call(other, "GetRecords", STREAMS, ShardIterator=token)
    assert response.status_code == 400
    assert response.json()["__type"].endswith("ResourceNotFoundException")


async def test_records_trimmed_past_an_iterator_are_refused(dyn: Aws, cloud: FastAPI) -> None:
    arn = await streamed(dyn, "dyn-trim")
    for item_id in ("a", "b", "c"):
        await put(dyn, "dyn-trim", item_id)
    token = (await iterator(dyn, arn, "TRIM_HORIZON")).json()["ShardIterator"]
    first = await records(dyn, token, Limit=1)
    assert len(first["Records"]) == 1
    async with cloud.state.sessions.begin() as session:
        ids = list(
            (
                await session.execute(
                    select(DynamoStreamRecord.id).order_by(DynamoStreamRecord.id).limit(2)
                )
            ).scalars()
        )
        await session.execute(delete(DynamoStreamRecord).where(DynamoStreamRecord.id.in_(ids)))
    response = await call(dyn, "GetRecords", STREAMS, ShardIterator=first["NextShardIterator"])
    assert response.status_code == 400
    assert response.json()["__type"].endswith("TrimmedDataAccessException")
