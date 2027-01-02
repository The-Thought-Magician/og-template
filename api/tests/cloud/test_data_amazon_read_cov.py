"""DynamoDB queries through the server's own routes, for the key conditions and the pages the other
query tests leave out: a query on the hash key alone of a table with a sort key returns the whole
partition; a begins_with on a number sort key is refused; a page of a query on an index with no
sort key follows the last item it showed; and a page that starts after the only item of a table
with no sort key shows nothing more."""

from .amazon_dynamo_support import call, create
from .conftest import Aws
from .test_data_amazon_items import dyn, dynamo_on  # noqa: F401


async def test_a_query_on_the_hash_key_alone_returns_the_whole_partition(dyn: Aws) -> None:
    await create(dyn, "dyn-sorted", hash_name="pk", range_name="sk")
    for sort in ("a", "b"):
        await call(
            dyn,
            "PutItem",
            TableName="dyn-sorted",
            Item={"pk": {"S": "p"}, "sk": {"S": sort}},
        )
    response = await call(
        dyn,
        "Query",
        TableName="dyn-sorted",
        KeyConditionExpression="pk = :p",
        ExpressionAttributeValues={":p": {"S": "p"}},
    )
    assert response.status_code == 200, response.text
    assert [item["sk"]["S"] for item in response.json()["Items"]] == ["a", "b"]


async def test_begins_with_needs_a_text_or_binary_sort_key(dyn: Aws) -> None:
    await create(dyn, "dyn-numbers", hash_name="pk", range_name="sk", range_type="N")
    response = await call(
        dyn,
        "Query",
        TableName="dyn-numbers",
        KeyConditionExpression="pk = :p AND begins_with(sk, :v)",
        ExpressionAttributeValues={":p": {"S": "p"}, ":v": {"N": "1"}},
    )
    assert response.status_code == 400, response.text
    assert response.json()["__type"].endswith("ValidationException")


async def test_a_page_of_an_index_with_no_sort_key_follows_its_last_item(dyn: Aws) -> None:
    response = await call(
        dyn,
        "CreateTable",
        TableName="dyn-by-group",
        KeySchema=[{"AttributeName": "id", "KeyType": "HASH"}],
        AttributeDefinitions=[
            {"AttributeName": "id", "AttributeType": "S"},
            {"AttributeName": "grp", "AttributeType": "S"},
        ],
        GlobalSecondaryIndexes=[
            {
                "IndexName": "by-grp",
                "KeySchema": [{"AttributeName": "grp", "KeyType": "HASH"}],
                "Projection": {"ProjectionType": "ALL"},
            }
        ],
        BillingMode="PAY_PER_REQUEST",
    )
    assert response.status_code == 200, response.text
    for item_id in ("x", "y", "z"):
        await call(
            dyn,
            "PutItem",
            TableName="dyn-by-group",
            Item={"id": {"S": item_id}, "grp": {"S": "g"}},
        )
    query = {
        "TableName": "dyn-by-group",
        "IndexName": "by-grp",
        "KeyConditionExpression": "grp = :g",
        "ExpressionAttributeValues": {":g": {"S": "g"}},
        "Limit": 1,
    }
    first = (await call(dyn, "Query", **query)).json()
    assert len(first["Items"]) == 1 and "LastEvaluatedKey" in first
    second = (await call(dyn, "Query", **query, ExclusiveStartKey=first["LastEvaluatedKey"])).json()
    assert len(second["Items"]) == 1
    assert second["Items"][0]["id"] != first["Items"][0]["id"]


async def test_a_page_after_the_only_item_of_a_table_with_no_sort_key_is_empty(dyn: Aws) -> None:
    await create(dyn, "dyn-only")
    await call(dyn, "PutItem", TableName="dyn-only", Item={"id": {"S": "a"}})
    response = await call(
        dyn,
        "Query",
        TableName="dyn-only",
        KeyConditionExpression="id = :a",
        ExpressionAttributeValues={":a": {"S": "a"}},
        ExclusiveStartKey={"id": {"S": "a"}},
    )
    assert response.status_code == 200, response.text
    assert response.json()["Count"] == 0


async def test_a_key_condition_takes_begins_with_as_its_only_function(dyn: Aws) -> None:
    await create(dyn, "dyn-fns", hash_name="pk", range_name="sk")
    response = await call(
        dyn,
        "Query",
        TableName="dyn-fns",
        KeyConditionExpression="pk = :p AND attribute_exists(sk)",
        ExpressionAttributeValues={":p": {"S": "p"}},
    )
    assert response.status_code == 400, response.text
    assert response.json()["__type"].endswith("ValidationException")
