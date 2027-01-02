"""DynamoDB single-item calls through the server's own routes: what each call returns with
ReturnValues and ReturnConsumedCapacity, the projections and the expressions they may not mix,
and the key and update refusals."""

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


async def seeded(aws: Aws, name: str = "dyn-items") -> None:
    await create(aws, name)
    response = await call(
        aws,
        "PutItem",
        TableName=name,
        Item={"id": {"S": "a"}, "n": {"N": "1"}, "tag": {"S": "old"}},
    )
    assert response.status_code == 200, response.text


async def test_put_returns_the_old_item_when_asked(dyn: Aws) -> None:
    await seeded(dyn)
    replaced = await call(
        dyn,
        "PutItem",
        TableName="dyn-items",
        Item={"id": {"S": "a"}, "n": {"N": "2"}},
        ReturnValues="ALL_OLD",
        ReturnConsumedCapacity="TOTAL",
    )
    assert replaced.status_code == 200, replaced.text
    body = replaced.json()
    assert body["Attributes"] == {"id": {"S": "a"}, "n": {"N": "1"}, "tag": {"S": "old"}}
    assert body["ConsumedCapacity"]["TableName"] == "dyn-items"
    fresh = await call(
        dyn, "PutItem", TableName="dyn-items", Item={"id": {"S": "b"}}, ReturnValues="ALL_OLD"
    )
    assert "Attributes" not in fresh.json()


async def test_a_failed_put_condition_can_show_the_item(dyn: Aws) -> None:
    await seeded(dyn)
    refused = await call(
        dyn,
        "PutItem",
        TableName="dyn-items",
        Item={"id": {"S": "a"}},
        ConditionExpression="attribute_not_exists(id)",
        ReturnValuesOnConditionCheckFailure="ALL_OLD",
    )
    assert refused.status_code == 400
    body = refused.json()
    assert body["__type"].endswith("ConditionalCheckFailedException")
    assert body["Item"] == {"id": {"S": "a"}, "n": {"N": "1"}, "tag": {"S": "old"}}


async def test_get_reports_capacity_and_checks_its_projection(dyn: Aws) -> None:
    await seeded(dyn)
    got = await call(
        dyn,
        "GetItem",
        TableName="dyn-items",
        Key={"id": {"S": "a"}},
        ConsistentRead=True,
        ReturnConsumedCapacity="TOTAL",
        ProjectionExpression="n",
    )
    assert got.json()["Item"] == {"n": {"N": "1"}}
    assert got.json()["ConsumedCapacity"]["TableName"] == "dyn-items"
    both = await call(
        dyn,
        "GetItem",
        TableName="dyn-items",
        Key={"id": {"S": "a"}},
        ProjectionExpression="n",
        AttributesToGet=["n"],
    )
    assert both.status_code == 400
    assert "Non-expression parameters" in both.json()["message"]
    empty = await call(
        dyn, "GetItem", TableName="dyn-items", Key={"id": {"S": "a"}}, AttributesToGet=[]
    )
    assert empty.status_code == 400
    legacy = await call(
        dyn, "GetItem", TableName="dyn-items", Key={"id": {"S": "a"}}, AttributesToGet=["tag"]
    )
    assert legacy.json()["Item"] == {"tag": {"S": "old"}}


async def test_get_needs_a_key(dyn: Aws) -> None:
    await seeded(dyn)
    response = await call(dyn, "GetItem", TableName="dyn-items")
    assert response.status_code == 400
    assert "must not be null" in response.json()["message"]


async def test_delete_returns_the_old_item_and_its_capacity(dyn: Aws) -> None:
    await seeded(dyn)
    deleted = await call(
        dyn,
        "DeleteItem",
        TableName="dyn-items",
        Key={"id": {"S": "a"}},
        ReturnValues="ALL_OLD",
        ReturnConsumedCapacity="TOTAL",
    )
    assert deleted.json()["Attributes"]["tag"] == {"S": "old"}
    assert deleted.json()["ConsumedCapacity"]["TableName"] == "dyn-items"


async def test_update_shows_the_changed_attributes_in_each_form(dyn: Aws) -> None:
    await seeded(dyn)
    common: dict[str, Any] = {
        "TableName": "dyn-items",
        "Key": {"id": {"S": "a"}},
        "UpdateExpression": "SET n = :v",
        "ExpressionAttributeValues": {":v": {"N": "5"}},
    }
    old_updated = await call(dyn, "UpdateItem", **common, ReturnValues="UPDATED_OLD")
    assert old_updated.json()["Attributes"] == {"n": {"N": "1"}}
    new_updated = await call(dyn, "UpdateItem", **common, ReturnValues="UPDATED_NEW")
    assert new_updated.json()["Attributes"] == {"n": {"N": "5"}}
    all_new = await call(dyn, "UpdateItem", **common, ReturnValues="ALL_NEW")
    assert all_new.json()["Attributes"] == {"id": {"S": "a"}, "n": {"N": "5"}, "tag": {"S": "old"}}
    all_old = await call(
        dyn, "UpdateItem", **common, ReturnValues="ALL_OLD", ReturnConsumedCapacity="INDEXES"
    )
    assert all_old.json()["Attributes"]["n"] == {"N": "5"}
    assert all_old.json()["ConsumedCapacity"]["TableName"] == "dyn-items"
    other = common | {
        "UpdateExpression": "SET tag = :v",
        "ExpressionAttributeValues": {":v": {"S": "x"}},
    }
    untouched = await call(dyn, "UpdateItem", **other, ReturnValues="UPDATED_OLD")
    assert untouched.json()["Attributes"] == {"tag": {"S": "old"}}


async def test_updated_old_shows_the_touched_attribute_before_the_change(dyn: Aws) -> None:
    await seeded(dyn)
    response = await call(
        dyn,
        "UpdateItem",
        TableName="dyn-items",
        Key={"id": {"S": "a"}},
        UpdateExpression="SET tag = :v",
        ExpressionAttributeValues={":v": {"S": "new"}},
        ReturnValues="UPDATED_NEW",
    )
    assert response.json()["Attributes"] == {"tag": {"S": "new"}}
    again = await call(
        dyn,
        "UpdateItem",
        TableName="dyn-items",
        Key={"id": {"S": "a"}},
        UpdateExpression="SET tag = :v",
        ExpressionAttributeValues={":v": {"S": "new"}},
        ReturnValues="UPDATED_OLD",
    )
    assert again.status_code == 200
    assert again.json()["Attributes"] == {"tag": {"S": "new"}}


async def test_legacy_attribute_updates_apply(dyn: Aws) -> None:
    await seeded(dyn)
    response = await call(
        dyn,
        "UpdateItem",
        TableName="dyn-items",
        Key={"id": {"S": "a"}},
        AttributeUpdates={
            "tag": {"Action": "PUT", "Value": {"S": "legacy"}},
            "n": {"Action": "ADD", "Value": {"N": "4"}},
        },
        ReturnValues="ALL_NEW",
    )
    assert response.status_code == 200, response.text
    assert response.json()["Attributes"] == {
        "id": {"S": "a"},
        "n": {"N": "5"},
        "tag": {"S": "legacy"},
    }


@pytest.mark.parametrize(
    ("operation", "params"),
    [
        ("PutItem", {"Item": {"id": {"S": "z"}}, "ReturnValues": "ALL_NEW"}),
        ("UpdateItem", {"Key": {"id": {"S": "a"}}, "ReturnValues": "SOME"}),
        ("DeleteItem", {"Key": {"id": {"S": "a"}}, "ReturnConsumedCapacity": "LOTS"}),
        (
            "PutItem",
            {
                "Item": {"id": {"S": "z"}},
                "ConditionExpression": "attribute_not_exists(id)",
                "Expected": {"id": {"Exists": False}},
            },
        ),
        (
            "UpdateItem",
            {
                "Key": {"id": {"S": "a"}},
                "UpdateExpression": "SET n = :v",
                "AttributeUpdates": {"n": {"Action": "PUT", "Value": {"N": "1"}}},
            },
        ),
        ("UpdateItem", {"Key": {"id": {"S": "a"}}, "UpdateExpression": "SET id = :v"}),
        (
            "UpdateItem",
            {
                "Key": {"id": {"S": "a"}},
                "UpdateExpression": "SET n = :v",
                "ExpressionAttributeNames": {"#x": 1},
            },
        ),
        (
            "UpdateItem",
            {
                "Key": {"id": {"S": "a"}},
                "AttributeUpdates": {"id": {"Action": "PUT", "Value": {"S": "b"}}},
            },
        ),
        ("UpdateItem", {"Key": {"id": {"S": "a"}}, "AttributeUpdates": {"n": {"Action": "PUT"}}}),
        ("UpdateItem", {"Key": {"id": {"S": "a"}}, "AttributeUpdates": {"n": {"Action": "ADD"}}}),
        (
            "UpdateItem",
            {
                "Key": {"id": {"S": "a"}},
                "AttributeUpdates": {"n": {"Action": "SWAP", "Value": {"N": "1"}}},
            },
        ),
        ("PutItem", {"Item": {"id": {"S": "z"}}, "ExpressionAttributeNames": {"#x": 1}}),
        (
            "GetItem",
            {
                "Key": {"id": {"S": "a"}},
                "ProjectionExpression": "n",
                "ExpressionAttributeNames": {"#x": True},
            },
        ),
    ],
)
async def test_item_calls_refuse_bad_parameters(
    dyn: Aws, operation: str, params: dict[str, Any]
) -> None:
    await seeded(dyn)
    response = await call(dyn, operation, TableName="dyn-items", **params)
    assert response.status_code == 400, response.text
