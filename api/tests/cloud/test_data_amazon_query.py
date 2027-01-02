"""DynamoDB Query and Scan through the server's own routes: key conditions on the table and on its
indexes, the sort operators, pages and their start keys, filters, projections, and parallel scan
segments."""

import base64
from collections.abc import AsyncIterator, Iterator
from typing import Any

import httpx
import pytest
from fastapi import FastAPI

from app.cloud.auth import add_key
from app.cloud.data.settings_amazon import dynamo_settings

from .amazon_dynamo_support import call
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


async def make(aws: Aws, name: str, **extra: Any) -> None:
    body: dict[str, Any] = {
        "TableName": name,
        "KeySchema": [
            {"AttributeName": "pk", "KeyType": "HASH"},
            {"AttributeName": "sk", "KeyType": "RANGE"},
        ],
        "AttributeDefinitions": [
            {"AttributeName": "pk", "AttributeType": "S"},
            {"AttributeName": "sk", "AttributeType": "N"},
        ],
        "BillingMode": "PAY_PER_REQUEST",
    }
    body |= extra
    response = await call(aws, "CreateTable", **body)
    assert response.status_code == 200, response.text


async def put(aws: Aws, name: str, item: dict[str, Any]) -> None:
    response = await call(aws, "PutItem", TableName=name, Item=item)
    assert response.status_code == 200, response.text


async def seed_events(aws: Aws, name: str = "dyn-events") -> None:
    await make(aws, name)
    for number in (1, 2, 3, 4):
        await put(
            aws,
            name,
            {"pk": {"S": "p"}, "sk": {"N": str(number)}, "tag": {"S": f"t{number % 2}"}},
        )
    await put(aws, name, {"pk": {"S": "q"}, "sk": {"N": "9"}, "tag": {"S": "t0"}})


async def query(
    aws: Aws, name: str, expression: str, values: dict[str, Any], **extra: Any
) -> httpx.Response:
    return await call(
        aws,
        "Query",
        TableName=name,
        KeyConditionExpression=expression,
        ExpressionAttributeValues=values,
        **extra,
    )


async def numbers_of(response: httpx.Response) -> list[str]:
    assert response.status_code == 200, response.text
    return [item["sk"]["N"] for item in response.json()["Items"]]


@pytest.mark.parametrize(
    ("expression", "expected"),
    [
        ("pk = :p AND sk = :a", ["2"]),
        ("pk = :p AND sk < :a", ["1"]),
        ("pk = :p AND sk <= :a", ["1", "2"]),
        ("pk = :p AND sk > :a", ["3", "4"]),
        ("pk = :p AND sk >= :a", ["2", "3", "4"]),
        ("pk = :p AND sk BETWEEN :a AND :c", ["2", "3"]),
        ("pk = :p", ["1", "2", "3", "4"]),
    ],
)
async def test_sort_key_conditions_on_a_number(
    dyn: Aws, expression: str, expected: list[str]
) -> None:
    await seed_events(dyn)
    values = {":p": {"S": "p"}, ":a": {"N": "2"}, ":c": {"N": "3"}}
    used = {name: value for name, value in values.items() if name in expression}
    assert await numbers_of(await query(dyn, "dyn-events", expression, used)) == expected


async def test_query_in_descending_order_with_a_limit(dyn: Aws) -> None:
    await seed_events(dyn)
    values = {":p": {"S": "p"}}
    response = await query(dyn, "dyn-events", "pk = :p", values, ScanIndexForward=False, Limit=2)
    assert await numbers_of(response) == ["4", "3"]
    assert response.json()["LastEvaluatedKey"] == {"pk": {"S": "p"}, "sk": {"N": "3"}}
    after = await query(
        dyn,
        "dyn-events",
        "pk = :p",
        values,
        ScanIndexForward=False,
        Limit=2,
        ExclusiveStartKey=response.json()["LastEvaluatedKey"],
    )
    assert await numbers_of(after) == ["2", "1"]


async def test_query_with_a_legacy_key_condition(dyn: Aws) -> None:
    await seed_events(dyn)
    response = await call(
        dyn,
        "Query",
        TableName="dyn-events",
        KeyConditions={
            "pk": {"AttributeValueList": [{"S": "p"}], "ComparisonOperator": "EQ"},
            "sk": {"AttributeValueList": [{"N": "3"}], "ComparisonOperator": "GE"},
        },
    )
    assert await numbers_of(response) == ["3", "4"]


async def test_sort_key_conditions_on_text_and_binary(dyn: Aws) -> None:
    await make(
        dyn,
        "dyn-texts",
        AttributeDefinitions=[
            {"AttributeName": "pk", "AttributeType": "S"},
            {"AttributeName": "sk", "AttributeType": "S"},
        ],
    )
    for word in ("apple", "apricot", "banana"):
        await put(dyn, "dyn-texts", {"pk": {"S": "p"}, "sk": {"S": word}})
    found = await query(
        dyn,
        "dyn-texts",
        "pk = :p AND begins_with(sk, :w)",
        {":p": {"S": "p"}, ":w": {"S": "ap"}},
    )
    assert [i["sk"]["S"] for i in found.json()["Items"]] == ["apple", "apricot"]
    between = await query(
        dyn,
        "dyn-texts",
        "pk = :p AND sk BETWEEN :a AND :b",
        {":p": {"S": "p"}, ":a": {"S": "b"}, ":b": {"S": "c"}},
    )
    assert between.status_code == 200, between.text
    assert [i["sk"]["S"] for i in between.json()["Items"]] == ["banana"]

    await make(
        dyn,
        "dyn-blobs",
        AttributeDefinitions=[
            {"AttributeName": "pk", "AttributeType": "S"},
            {"AttributeName": "sk", "AttributeType": "B"},
        ],
    )
    for raw in (b"\x01\x02", b"\x01\x03", b"\x02\x00"):
        await put(dyn, "dyn-blobs", {"pk": {"S": "p"}, "sk": {"B": base64.b64encode(raw).decode()}})
    prefix = base64.b64encode(b"\x01").decode()
    blobs = await query(
        dyn,
        "dyn-blobs",
        "pk = :p AND begins_with(sk, :w)",
        {":p": {"S": "p"}, ":w": {"B": prefix}},
    )
    assert len(blobs.json()["Items"]) == 2
    ordered = await query(
        dyn,
        "dyn-blobs",
        "pk = :p AND sk > :b",
        {":p": {"S": "p"}, ":b": {"B": base64.b64encode(b"\x01\x02").decode()}},
    )
    assert len(ordered.json()["Items"]) == 2


@pytest.mark.parametrize(
    ("expression", "values"),
    [
        ("pk = :p AND sk <> :a", {":p": {"S": "p"}, ":a": {"N": "1"}}),
        ("pk = :p AND sk = :a AND sk < :b", {":p": {"S": "p"}, ":a": {"N": "1"}, ":b": {"N": "2"}}),
        ("pk = :p AND tag = :a", {":p": {"S": "p"}, ":a": {"S": "t0"}}),
        ("pk = :p AND pk = :p", {":p": {"S": "p"}}),
        ("pk < :p", {":p": {"S": "p"}}),
        ("pk = :p AND sk = :s", {":p": {"S": "p"}, ":s": {"S": "text"}}),
        ("pk = :p AND attribute_exists(sk)", {":p": {"S": "p"}}),
        ("pk = :p AND sk.inner = :a", {":p": {"S": "p"}, ":a": {"N": "1"}}),
        ("sk = :a", {":a": {"N": "1"}}),
        ("pk = :n", {":n": {"N": "1"}}),
        ("pk = :p AND begins_with(sk, :w)", {":p": {"S": "p"}, ":w": {"N": "1"}}),
        ("pk = :p AND sk = :s", {":p": {"S": "p"}, ":s": {"N": "abc"}}),
        ("pk = sk", {}),
    ],
)
async def test_key_conditions_that_are_not_supported_are_refused(
    dyn: Aws, expression: str, values: dict[str, Any]
) -> None:
    await seed_events(dyn)
    response = await query(dyn, "dyn-events", expression, values)
    assert response.status_code == 400, response.text
    assert response.json()["__type"].endswith("ValidationException")


async def test_key_condition_on_a_table_with_no_sort_key(dyn: Aws) -> None:
    await make(
        dyn,
        "dyn-hash-only",
        KeySchema=[{"AttributeName": "pk", "KeyType": "HASH"}],
        AttributeDefinitions=[{"AttributeName": "pk", "AttributeType": "S"}],
    )
    await put(dyn, "dyn-hash-only", {"pk": {"S": "a"}})
    await put(dyn, "dyn-hash-only", {"pk": {"S": "b"}})
    found = await query(dyn, "dyn-hash-only", "pk = :p", {":p": {"S": "a"}})
    assert [i["pk"]["S"] for i in found.json()["Items"]] == ["a"]
    sorted_out = await query(
        dyn,
        "dyn-hash-only",
        "pk = :p AND other = :x",
        {":p": {"S": "a"}, ":x": {"S": "x"}},
    )
    assert sorted_out.status_code == 400


async def test_key_condition_with_a_hash_value_that_is_not_a_value(dyn: Aws) -> None:
    await seed_events(dyn)
    response = await call(
        dyn,
        "Query",
        TableName="dyn-events",
        KeyConditionExpression="pk = sk",
    )
    assert response.status_code == 400
    assert response.json()["__type"].endswith("ValidationException")


async def test_query_paging_on_a_table_with_only_a_hash_key(dyn: Aws) -> None:
    await make(
        dyn,
        "dyn-pages-hash",
        KeySchema=[{"AttributeName": "pk", "KeyType": "HASH"}],
        AttributeDefinitions=[{"AttributeName": "pk", "AttributeType": "S"}],
    )
    for word in ("a", "b", "c"):
        await put(dyn, "dyn-pages-hash", {"pk": {"S": word}, "value": {"S": word * 2}})
    scanned = await call(dyn, "Scan", TableName="dyn-pages-hash", Limit=2)
    body = scanned.json()
    assert len(body["Items"]) == 2
    rest = await call(
        dyn,
        "Scan",
        TableName="dyn-pages-hash",
        ExclusiveStartKey=body["LastEvaluatedKey"],
    )
    assert [i["pk"]["S"] for i in rest.json()["Items"]] == ["c"]


async def test_a_start_key_with_the_wrong_parts_is_refused(dyn: Aws) -> None:
    await seed_events(dyn)
    response = await query(
        dyn,
        "dyn-events",
        "pk = :p",
        {":p": {"S": "p"}},
        ExclusiveStartKey={"pk": {"S": "p"}},
    )
    assert response.status_code == 400
    assert "starting key is invalid" in response.json()["message"]


async def test_a_page_stops_before_one_megabyte(dyn: Aws) -> None:
    await make(dyn, "dyn-big")
    blob = "x" * (300 * 1024)
    for number in range(4):
        await put(dyn, "dyn-big", {"pk": {"S": "p"}, "sk": {"N": str(number)}, "blob": {"S": blob}})
    first = await query(dyn, "dyn-big", "pk = :p", {":p": {"S": "p"}})
    body = first.json()
    assert body["Count"] == 3
    assert body["LastEvaluatedKey"] == {"pk": {"S": "p"}, "sk": {"N": "2"}}


async def test_query_filters_and_projects(dyn: Aws) -> None:
    await seed_events(dyn)
    response = await query(
        dyn,
        "dyn-events",
        "pk = :p",
        {":p": {"S": "p"}, ":t": {"S": "t1"}},
        FilterExpression="tag = :t",
        ProjectionExpression="sk",
    )
    body = response.json()
    assert body["Count"] == 2
    assert body["ScannedCount"] == 4
    assert body["Items"] == [{"sk": {"N": "1"}}, {"sk": {"N": "3"}}]


async def test_a_legacy_query_filter_is_applied(dyn: Aws) -> None:
    await seed_events(dyn)
    response = await call(
        dyn,
        "Query",
        TableName="dyn-events",
        KeyConditionExpression="pk = :p",
        ExpressionAttributeValues={":p": {"S": "p"}},
        QueryFilter={"tag": {"AttributeValueList": [{"S": "t0"}], "ComparisonOperator": "EQ"}},
    )
    assert response.json()["Count"] == 2


async def test_filters_that_test_a_key_are_refused(dyn: Aws) -> None:
    await seed_events(dyn)
    direct = await query(
        dyn,
        "dyn-events",
        "pk = :p",
        {":p": {"S": "p"}, ":v": {"N": "1"}},
        FilterExpression="sk = :v",
    )
    assert direct.status_code == 400
    deep = await query(
        dyn,
        "dyn-events",
        "pk = :p",
        {":p": {"S": "p"}, ":v": {"S": "q"}},
        FilterExpression="NOT (tag = :v OR pk = :v)",
    )
    assert deep.status_code == 400
    assert "Primary key attribute: pk" in deep.json()["message"]


async def test_filter_and_legacy_filter_cannot_both_be_given(dyn: Aws) -> None:
    await seed_events(dyn)
    response = await query(
        dyn,
        "dyn-events",
        "pk = :p",
        {":p": {"S": "p"}, ":t": {"S": "t1"}},
        FilterExpression="tag = :t",
        QueryFilter={"tag": {"AttributeValueList": [{"S": "t1"}], "ComparisonOperator": "EQ"}},
    )
    assert response.status_code == 400
    assert "Can not use both" in response.json()["message"]


async def test_key_expression_and_legacy_conditions_cannot_both_be_given(dyn: Aws) -> None:
    await seed_events(dyn)
    response = await call(
        dyn,
        "Query",
        TableName="dyn-events",
        KeyConditionExpression="pk = :p",
        ExpressionAttributeValues={":p": {"S": "p"}},
        KeyConditions={"pk": {"AttributeValueList": [{"S": "p"}], "ComparisonOperator": "EQ"}},
    )
    assert response.status_code == 400
    neither = await call(dyn, "Query", TableName="dyn-events")
    assert neither.status_code == 400
    assert "KeyConditionExpression" in neither.json()["message"]


async def test_query_needs_a_boolean_scan_direction(dyn: Aws) -> None:
    await seed_events(dyn)
    response = await query(dyn, "dyn-events", "pk = :p", {":p": {"S": "p"}}, ScanIndexForward="yes")
    assert response.status_code == 400


async def test_select_modes_are_checked(dyn: Aws) -> None:
    await seed_events(dyn)
    values = {":p": {"S": "p"}}
    counted = await query(dyn, "dyn-events", "pk = :p", values, Select="COUNT")
    assert counted.json()["Count"] == 4
    assert counted.json()["ScannedCount"] == 4
    assert "Items" not in counted.json()
    bad = await query(dyn, "dyn-events", "pk = :p", values, Select="MANY")
    assert bad.status_code == 400
    specific = await query(dyn, "dyn-events", "pk = :p", values, Select="SPECIFIC_ATTRIBUTES")
    assert specific.status_code == 400
    counted_with_names = await query(
        dyn,
        "dyn-events",
        "pk = :p",
        values,
        Select="COUNT",
        AttributesToGet=["sk"],
    )
    assert counted_with_names.status_code == 400
    projected = await query(dyn, "dyn-events", "pk = :p", values, Select="ALL_PROJECTED_ATTRIBUTES")
    assert projected.status_code == 400


async def test_consumed_capacity_is_reported_when_asked(dyn: Aws) -> None:
    await seed_events(dyn)
    response = await query(
        dyn,
        "dyn-events",
        "pk = :p",
        {":p": {"S": "p"}},
        ReturnConsumedCapacity="TOTAL",
        ConsistentRead=True,
    )
    assert response.json()["ConsumedCapacity"]["TableName"] == "dyn-events"


async def make_indexed(aws: Aws, name: str) -> None:
    response = await call(
        aws,
        "CreateTable",
        TableName=name,
        KeySchema=[{"AttributeName": "pk", "KeyType": "HASH"}],
        AttributeDefinitions=[
            {"AttributeName": "pk", "AttributeType": "S"},
            {"AttributeName": "tag", "AttributeType": "S"},
            {"AttributeName": "n", "AttributeType": "N"},
        ],
        BillingMode="PAY_PER_REQUEST",
        GlobalSecondaryIndexes=[
            {
                "IndexName": "by-tag",
                "KeySchema": [
                    {"AttributeName": "tag", "KeyType": "HASH"},
                    {"AttributeName": "n", "KeyType": "RANGE"},
                ],
                "Projection": {"ProjectionType": "KEYS_ONLY"},
            }
        ],
    )
    assert response.status_code == 200, response.text
    for number, tag in ((1, "red"), (2, "blue"), (3, "red")):
        await put(
            aws,
            name,
            {
                "pk": {"S": f"item-{number}"},
                "tag": {"S": tag},
                "n": {"N": str(number)},
                "extra": {"S": "hidden"},
            },
        )


async def test_an_index_query_gives_its_projection(dyn: Aws) -> None:
    await make_indexed(dyn, "dyn-indexed")
    response = await query(
        dyn,
        "dyn-indexed",
        "tag = :t",
        {":t": {"S": "red"}},
        IndexName="by-tag",
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["Count"] == 2
    assert all(set(item) == {"pk", "tag", "n"} for item in body["Items"])
    assert [i["n"]["N"] for i in body["Items"]] == ["1", "3"]


async def test_an_index_query_pages_and_sorts(dyn: Aws) -> None:
    await make_indexed(dyn, "dyn-indexed-page")
    first = await query(
        dyn,
        "dyn-indexed-page",
        "tag = :t",
        {":t": {"S": "red"}},
        IndexName="by-tag",
        ScanIndexForward=False,
        Limit=1,
    )
    body = first.json()
    assert [i["n"]["N"] for i in body["Items"]] == ["3"]
    assert body["LastEvaluatedKey"]["pk"] == {"S": "item-3"}
    rest = await query(
        dyn,
        "dyn-indexed-page",
        "tag = :t",
        {":t": {"S": "red"}},
        IndexName="by-tag",
        ScanIndexForward=False,
        ExclusiveStartKey=body["LastEvaluatedKey"],
    )
    assert [i["n"]["N"] for i in rest.json()["Items"]] == ["1"]


async def test_index_query_checks_its_name_and_reads(dyn: Aws) -> None:
    await make_indexed(dyn, "dyn-indexed-check")
    unknown = await query(
        dyn, "dyn-indexed-check", "tag = :t", {":t": {"S": "red"}}, IndexName="by-nothing"
    )
    assert unknown.status_code == 400
    consistent = await query(
        dyn,
        "dyn-indexed-check",
        "tag = :t",
        {":t": {"S": "red"}},
        IndexName="by-tag",
        ConsistentRead=True,
    )
    assert consistent.status_code == 400
    between = await query(
        dyn,
        "dyn-indexed-check",
        "tag = :t AND n BETWEEN :a AND :b",
        {":t": {"S": "red"}, ":a": {"N": "2"}, ":b": {"N": "3"}},
        IndexName="by-tag",
    )
    assert [i["n"]["N"] for i in between.json()["Items"]] == ["3"]
    keyed = await query(
        dyn,
        "dyn-indexed-check",
        "tag = :t",
        {":t": {"S": "red"}},
        IndexName="by-tag",
        ExclusiveStartKey={"pk": {"S": "item-1"}, "tag": {"S": "red"}, "n": {"N": "1"}},
    )
    assert [i["n"]["N"] for i in keyed.json()["Items"]] == ["3"]


async def test_all_projected_attributes_needs_an_index(dyn: Aws) -> None:
    await make_indexed(dyn, "dyn-projected")
    on_index = await query(
        dyn,
        "dyn-projected",
        "tag = :t",
        {":t": {"S": "blue"}},
        IndexName="by-tag",
        Select="ALL_PROJECTED_ATTRIBUTES",
    )
    assert on_index.status_code == 200
    on_table = await query(
        dyn, "dyn-projected", "pk = :p", {":p": {"S": "item-1"}}, Select="ALL_PROJECTED_ATTRIBUTES"
    )
    assert on_table.status_code == 400


async def test_scan_reads_pages_segments_and_filters(dyn: Aws) -> None:
    await seed_events(dyn)
    everything = await call(dyn, "Scan", TableName="dyn-events")
    assert everything.json()["Count"] == 5
    filtered = await call(
        dyn,
        "Scan",
        TableName="dyn-events",
        FilterExpression="tag = :t",
        ExpressionAttributeValues={":t": {"S": "t0"}},
    )
    assert filtered.json()["Count"] == 3
    counted = await call(dyn, "Scan", TableName="dyn-events", Select="COUNT", Limit=2)
    assert counted.json()["Count"] == 2
    assert "Items" not in counted.json()
    assert "LastEvaluatedKey" in counted.json()


async def test_scan_segments_split_the_rows(dyn: Aws) -> None:
    await seed_events(dyn)
    seen: list[str] = []
    for segment in range(3):
        response = await call(dyn, "Scan", TableName="dyn-events", TotalSegments=3, Segment=segment)
        assert response.status_code == 200, response.text
        seen += [i["pk"]["S"] + i["sk"]["N"] for i in response.json()["Items"]]
    assert sorted(seen) == ["p1", "p2", "p3", "p4", "q9"]


@pytest.mark.parametrize(
    "params",
    [
        {"TotalSegments": 3},
        {"Segment": 0},
        {"TotalSegments": 2, "Segment": 2},
    ],
)
async def test_scan_segments_must_be_valid(dyn: Aws, params: dict[str, Any]) -> None:
    await seed_events(dyn)
    response = await call(dyn, "Scan", TableName="dyn-events", **params)
    assert response.status_code == 400


async def test_scan_pages_and_start_keys(dyn: Aws) -> None:
    await seed_events(dyn)
    first = await call(dyn, "Scan", TableName="dyn-events", Limit=2)
    body = first.json()
    assert body["Count"] == 2
    second = await call(
        dyn,
        "Scan",
        TableName="dyn-events",
        Limit=10,
        ExclusiveStartKey=body["LastEvaluatedKey"],
    )
    assert second.json()["Count"] == 3
    bad = await call(dyn, "Scan", TableName="dyn-events", ExclusiveStartKey={"pk": {"S": "p"}})
    assert bad.status_code == 400


async def test_scan_of_an_index_and_its_consistency_rule(dyn: Aws) -> None:
    await make_indexed(dyn, "dyn-scan-index")
    scanned = await call(dyn, "Scan", TableName="dyn-scan-index", IndexName="by-tag")
    assert scanned.json()["Count"] == 3
    consistent = await call(
        dyn,
        "Scan",
        TableName="dyn-scan-index",
        IndexName="by-tag",
        ConsistentRead=True,
    )
    assert consistent.status_code == 400
    unknown = await call(dyn, "Scan", TableName="dyn-scan-index", IndexName="none-here")
    assert unknown.status_code == 400


async def test_scan_select_and_projection(dyn: Aws) -> None:
    await seed_events(dyn)
    projected = await call(
        dyn,
        "Scan",
        TableName="dyn-events",
        ProjectionExpression="sk",
        Limit=1,
        ReturnConsumedCapacity="TOTAL",
    )
    assert projected.json()["Items"] == [{"sk": {"N": "1"}}]
    assert projected.json()["ConsumedCapacity"]["TableName"] == "dyn-events"
    specific = await call(dyn, "Scan", TableName="dyn-events", Select="SPECIFIC_ATTRIBUTES")
    assert specific.status_code == 400
    bad_mode = await call(dyn, "Scan", TableName="dyn-events", Select="EVERYTHING")
    assert bad_mode.status_code == 400
