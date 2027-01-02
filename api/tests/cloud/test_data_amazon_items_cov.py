"""DynamoDB item calls through the server's own routes, for the checks the other item tests leave
out: a GetItem with no key is refused, and an UpdateItem returns the old or the new values of the
attributes it touched only when it touched any that exist in that state (a SET of a new attribute
returns nothing under UPDATED_OLD, and a REMOVE returns nothing under UPDATED_NEW)."""

from .amazon_dynamo_support import call
from .conftest import Aws
from .test_data_amazon_items import dyn, dynamo_on, seeded  # noqa: F401


async def test_a_get_without_a_key_is_refused(dyn: Aws) -> None:
    await seeded(dyn)
    response = await call(dyn, "GetItem", TableName="dyn-items")
    assert response.status_code == 400, response.text
    assert response.json()["__type"].endswith("ValidationException")


async def test_updated_old_shows_nothing_when_the_touched_attribute_is_new(dyn: Aws) -> None:
    await seeded(dyn)
    response = await call(
        dyn,
        "UpdateItem",
        TableName="dyn-items",
        Key={"id": {"S": "a"}},
        UpdateExpression="SET fresh = :v",
        ExpressionAttributeValues={":v": {"S": "new"}},
        ReturnValues="UPDATED_OLD",
    )
    assert response.status_code == 200, response.text
    assert "Attributes" not in response.json()


async def test_updated_new_shows_nothing_when_the_touched_attribute_is_removed(dyn: Aws) -> None:
    await seeded(dyn)
    response = await call(
        dyn,
        "UpdateItem",
        TableName="dyn-items",
        Key={"id": {"S": "a"}},
        UpdateExpression="REMOVE tag",
        ReturnValues="UPDATED_NEW",
    )
    assert response.status_code == 200, response.text
    assert "Attributes" not in response.json()


async def test_a_conditional_failure_on_a_missing_item_shows_no_item(dyn: Aws) -> None:
    await seeded(dyn)
    response = await call(
        dyn,
        "UpdateItem",
        TableName="dyn-items",
        Key={"id": {"S": "nobody"}},
        UpdateExpression="SET tag = :v",
        ConditionExpression="attribute_exists(id)",
        ExpressionAttributeValues={":v": {"S": "x"}},
        ReturnValuesOnConditionCheckFailure="ALL_OLD",
    )
    assert response.status_code == 400, response.text
    assert response.json()["__type"].endswith("ConditionalCheckFailedException")
    assert "Item" not in response.json()


async def test_return_values_none_answers_no_attributes(dyn: Aws) -> None:
    await seeded(dyn)
    response = await call(
        dyn,
        "UpdateItem",
        TableName="dyn-items",
        Key={"id": {"S": "a"}},
        UpdateExpression="SET tag = :v",
        ExpressionAttributeValues={":v": {"S": "new"}},
        ReturnValues="NONE",
    )
    assert response.status_code == 200, response.text
    assert "Attributes" not in response.json()
