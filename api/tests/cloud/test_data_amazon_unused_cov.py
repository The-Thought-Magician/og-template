"""DynamoDB refuses an ExpressionAttributeNames or ExpressionAttributeValues entry that no
expression in the request uses, in every call that takes them. The refusal comes before any
condition is checked, as DynamoDB validates the whole request first, so a failed condition does
not hide it."""

from .amazon_dynamo_support import call
from .conftest import Aws
from .test_data_amazon_items import dyn, dynamo_on, seeded  # noqa: F401


def _refused(response_text: str, status: int) -> None:
    assert status == 400, response_text


async def test_get_refuses_an_unused_name(dyn: Aws) -> None:
    await seeded(dyn)
    response = await call(
        dyn,
        "GetItem",
        TableName="dyn-items",
        Key={"id": {"S": "a"}},
        ProjectionExpression="tag",
        ExpressionAttributeNames={"#tag": "tag", "#spare": "spare"},
    )
    _refused(response.text, response.status_code)
    assert response.json()["__type"].endswith("ValidationException")
    assert "#spare" in response.json()["message"]


async def test_put_refuses_an_unused_value_even_when_its_condition_fails(dyn: Aws) -> None:
    await seeded(dyn)
    response = await call(
        dyn,
        "PutItem",
        TableName="dyn-items",
        Item={"id": {"S": "a"}},
        ConditionExpression="attribute_not_exists(id)",
        ExpressionAttributeValues={":spare": {"S": "x"}},
    )
    _refused(response.text, response.status_code)
    assert response.json()["__type"].endswith("ValidationException")
    assert ":spare" in response.json()["message"]


async def test_update_refuses_an_unused_name_even_when_its_condition_fails(dyn: Aws) -> None:
    await seeded(dyn)
    response = await call(
        dyn,
        "UpdateItem",
        TableName="dyn-items",
        Key={"id": {"S": "a"}},
        UpdateExpression="SET tag = :v",
        ConditionExpression="attribute_not_exists(id)",
        ExpressionAttributeNames={"#spare": "spare"},
        ExpressionAttributeValues={":v": {"S": "new"}},
    )
    _refused(response.text, response.status_code)
    assert response.json()["__type"].endswith("ValidationException")
    assert "#spare" in response.json()["message"]


async def test_delete_refuses_an_unused_value_even_when_its_condition_fails(dyn: Aws) -> None:
    await seeded(dyn)
    response = await call(
        dyn,
        "DeleteItem",
        TableName="dyn-items",
        Key={"id": {"S": "a"}},
        ConditionExpression="attribute_not_exists(id)",
        ExpressionAttributeValues={":spare": {"S": "x"}},
    )
    _refused(response.text, response.status_code)
    assert response.json()["__type"].endswith("ValidationException")


async def test_query_refuses_an_unused_value(dyn: Aws) -> None:
    await seeded(dyn)
    response = await call(
        dyn,
        "Query",
        TableName="dyn-items",
        KeyConditionExpression="id = :k",
        ExpressionAttributeValues={":k": {"S": "a"}, ":spare": {"S": "x"}},
    )
    _refused(response.text, response.status_code)
    assert response.json()["__type"].endswith("ValidationException")
    assert ":spare" in response.json()["message"]


async def test_scan_refuses_an_unused_name(dyn: Aws) -> None:
    await seeded(dyn)
    response = await call(
        dyn,
        "Scan",
        TableName="dyn-items",
        FilterExpression="tag = :v",
        ExpressionAttributeNames={"#spare": "spare"},
        ExpressionAttributeValues={":v": {"S": "old"}},
    )
    _refused(response.text, response.status_code)
    assert response.json()["__type"].endswith("ValidationException")


async def test_batch_get_refuses_an_unused_name(dyn: Aws) -> None:
    await seeded(dyn)
    response = await call(
        dyn,
        "BatchGetItem",
        RequestItems={
            "dyn-items": {
                "Keys": [{"id": {"S": "a"}}],
                "ProjectionExpression": "tag",
                "ExpressionAttributeNames": {"#spare": "spare"},
            }
        },
    )
    _refused(response.text, response.status_code)
    assert response.json()["__type"].endswith("ValidationException")


async def test_transact_get_refuses_an_unused_name(dyn: Aws) -> None:
    await seeded(dyn)
    response = await call(
        dyn,
        "TransactGetItems",
        TransactItems=[
            {
                "Get": {
                    "TableName": "dyn-items",
                    "Key": {"id": {"S": "a"}},
                    "ProjectionExpression": "tag",
                    "ExpressionAttributeNames": {"#spare": "spare"},
                }
            }
        ],
    )
    _refused(response.text, response.status_code)
    assert response.json()["__type"].endswith("ValidationException")


async def test_transact_write_refuses_an_unused_value_even_when_a_condition_fails(
    dyn: Aws,
) -> None:
    await seeded(dyn)
    response = await call(
        dyn,
        "TransactWriteItems",
        TransactItems=[
            {
                "ConditionCheck": {
                    "TableName": "dyn-items",
                    "Key": {"id": {"S": "a"}},
                    "ConditionExpression": "attribute_not_exists(id)",
                    "ExpressionAttributeValues": {":spare": {"S": "x"}},
                }
            }
        ],
    )
    _refused(response.text, response.status_code)
    assert response.json()["__type"].endswith("ValidationException")
    assert ":spare" in response.json()["message"]
