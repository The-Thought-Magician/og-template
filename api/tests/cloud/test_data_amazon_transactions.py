"""DynamoDB transactions through the server's own routes: TransactGetItems reads a set of items
together; TransactWriteItems writes them all or none, with their condition checks, the reasons for
a cancel, the size limit, and the client token that makes a repeat answer the first."""

from collections.abc import AsyncIterator, Iterator
from datetime import UTC, datetime, timedelta
from typing import Any

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy import update

from app.cloud.auth import add_key
from app.cloud.data.settings_amazon import dynamo_settings
from app.cloud.data.tables_amazon import DynamoToken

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
    await create(aws, "dyn-ledger")
    for item_id, balance in (("a", "10"), ("b", "20")):
        response = await call(
            aws,
            "PutItem",
            TableName="dyn-ledger",
            Item={"id": {"S": item_id}, "balance": {"N": balance}},
        )
        assert response.status_code == 200, response.text


async def write(aws: Aws, items: list[dict[str, Any]], **extra: Any) -> httpx.Response:
    return await call(aws, "TransactWriteItems", TransactItems=items, **extra)


async def balance_of(aws: Aws, item_id: str) -> Any:
    got = await call(aws, "GetItem", TableName="dyn-ledger", Key={"id": {"S": item_id}})
    return got.json().get("Item", {}).get("balance")


async def test_transact_get_reads_items_in_order(dyn: Aws) -> None:
    await seed(dyn)
    response = await call(
        dyn,
        "TransactGetItems",
        TransactItems=[
            {"Get": {"TableName": "dyn-ledger", "Key": {"id": {"S": "b"}}}},
            {"Get": {"TableName": "dyn-ledger", "Key": {"id": {"S": "zz"}}}},
            {
                "Get": {
                    "TableName": "dyn-ledger",
                    "Key": {"id": {"S": "a"}},
                    "ProjectionExpression": "balance",
                }
            },
        ],
        ReturnConsumedCapacity="TOTAL",
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["Responses"] == [
        {"Item": {"id": {"S": "b"}, "balance": {"N": "20"}}},
        {},
        {"Item": {"balance": {"N": "10"}}},
    ]
    assert body["ConsumedCapacity"][0]["TableName"] == "dyn-ledger"


async def test_transact_get_with_no_capacity_report(dyn: Aws) -> None:
    await seed(dyn)
    response = await call(
        dyn,
        "TransactGetItems",
        TransactItems=[{"Get": {"TableName": "dyn-ledger", "Key": {"id": {"S": "a"}}}}],
    )
    assert "ConsumedCapacity" not in response.json()


@pytest.mark.parametrize(
    "items",
    [
        [],
        [{"Put": {"TableName": "dyn-ledger", "Key": {"id": {"S": "a"}}}}],
        [{"Get": {"TableName": "dyn-ledger", "Key": {"id": {"S": "a"}}}, "Extra": {}}],
        [{"Get": "not an object"}],
        [{"Get": {"TableName": "dyn-ledger"}}],
        "not a list",
    ],
)
async def test_transact_get_refuses_bad_shapes(dyn: Aws, items: Any) -> None:
    await seed(dyn)
    response = await call(dyn, "TransactGetItems", TransactItems=items)
    assert response.status_code == 400, response.text


async def test_transact_get_of_a_missing_table_or_another_prefix(dyn: Aws) -> None:
    missing = await call(
        dyn,
        "TransactGetItems",
        TransactItems=[{"Get": {"TableName": "dyn-none", "Key": {"id": {"S": "a"}}}}],
    )
    assert missing.json()["__type"].endswith("ResourceNotFoundException")
    foreign = await call(
        dyn,
        "TransactGetItems",
        TransactItems=[{"Get": {"TableName": "other-ledger", "Key": {"id": {"S": "a"}}}}],
    )
    assert foreign.json()["__type"].endswith("AccessDeniedException")


async def test_transact_write_puts_updates_and_deletes_together(dyn: Aws) -> None:
    await seed(dyn)
    response = await write(
        dyn,
        [
            {"Put": {"TableName": "dyn-ledger", "Item": {"id": {"S": "c"}, "balance": {"N": "5"}}}},
            {
                "Update": {
                    "TableName": "dyn-ledger",
                    "Key": {"id": {"S": "a"}},
                    "UpdateExpression": "SET balance = balance + :d",
                    "ExpressionAttributeValues": {":d": {"N": "3"}},
                }
            },
            {"Delete": {"TableName": "dyn-ledger", "Key": {"id": {"S": "b"}}}},
        ],
        ReturnConsumedCapacity="INDEXES",
    )
    assert response.status_code == 200, response.text
    assert response.json()["ConsumedCapacity"][0]["TableName"] == "dyn-ledger"
    assert await balance_of(dyn, "a") == {"N": "13"}
    assert await balance_of(dyn, "b") is None
    assert await balance_of(dyn, "c") == {"N": "5"}


async def test_transact_write_with_no_capacity_report(dyn: Aws) -> None:
    await seed(dyn)
    response = await write(
        dyn,
        [{"Delete": {"TableName": "dyn-ledger", "Key": {"id": {"S": "b"}}}}],
    )
    assert response.json() == {}


async def test_update_creates_a_missing_item_from_its_key(dyn: Aws) -> None:
    await seed(dyn)
    response = await write(
        dyn,
        [
            {
                "Update": {
                    "TableName": "dyn-ledger",
                    "Key": {"id": {"S": "new"}},
                    "UpdateExpression": "SET balance = :v",
                    "ExpressionAttributeValues": {":v": {"N": "7"}},
                }
            }
        ],
    )
    assert response.status_code == 200, response.text
    assert await balance_of(dyn, "new") == {"N": "7"}


async def test_a_condition_check_that_passes_writes_nothing(dyn: Aws) -> None:
    await seed(dyn)
    response = await write(
        dyn,
        [
            {
                "ConditionCheck": {
                    "TableName": "dyn-ledger",
                    "Key": {"id": {"S": "a"}},
                    "ConditionExpression": "balance = :v",
                    "ExpressionAttributeValues": {":v": {"N": "10"}},
                }
            },
            {"Put": {"TableName": "dyn-ledger", "Item": {"id": {"S": "d"}, "balance": {"N": "1"}}}},
        ],
    )
    assert response.status_code == 200, response.text
    assert await balance_of(dyn, "a") == {"N": "10"}
    assert await balance_of(dyn, "d") == {"N": "1"}


async def test_a_failed_condition_cancels_every_item(dyn: Aws) -> None:
    await seed(dyn)
    response = await write(
        dyn,
        [
            {"Put": {"TableName": "dyn-ledger", "Item": {"id": {"S": "e"}, "balance": {"N": "1"}}}},
            {
                "ConditionCheck": {
                    "TableName": "dyn-ledger",
                    "Key": {"id": {"S": "a"}},
                    "ConditionExpression": "balance > :v",
                    "ExpressionAttributeValues": {":v": {"N": "100"}},
                    "ReturnValuesOnConditionCheckFailure": "ALL_OLD",
                }
            },
        ],
    )
    assert response.status_code == 400
    body = response.json()
    assert body["__type"].endswith("TransactionCanceledException")
    assert body["CancellationReasons"][0] == {"Code": "None"}
    failed = body["CancellationReasons"][1]
    assert failed["Code"] == "ConditionalCheckFailed"
    assert failed["Item"] == {"id": {"S": "a"}, "balance": {"N": "10"}}
    assert "[None, ConditionalCheckFailed]" in body["message"]
    assert await balance_of(dyn, "e") is None


async def test_a_failed_condition_without_all_old_shows_no_item(dyn: Aws) -> None:
    await seed(dyn)
    response = await write(
        dyn,
        [
            {
                "Delete": {
                    "TableName": "dyn-ledger",
                    "Key": {"id": {"S": "a"}},
                    "ConditionExpression": "balance = :v",
                    "ExpressionAttributeValues": {":v": {"N": "99"}},
                }
            }
        ],
    )
    assert response.status_code == 400
    reason = response.json()["CancellationReasons"][0]
    assert reason == {"Code": "ConditionalCheckFailed", "Message": "The conditional request failed"}
    assert await balance_of(dyn, "a") == {"N": "10"}


@pytest.mark.parametrize(
    "entry",
    [
        {"Update": {"TableName": "dyn-ledger", "Key": {"id": {"S": "a"}}}},
        {"ConditionCheck": {"TableName": "dyn-ledger", "Key": {"id": {"S": "a"}}}},
        {"Put": {"TableName": "dyn-ledger", "Item": {"id": {"S": "a"}}}, "Delete": {}},
        {"Swap": {"TableName": "dyn-ledger", "Key": {"id": {"S": "a"}}}},
        {"Put": "not an object"},
        "not a dict",
    ],
)
async def test_transact_write_refuses_bad_entries(dyn: Aws, entry: Any) -> None:
    await seed(dyn)
    response = await write(dyn, [entry])
    assert response.status_code == 400, response.text


async def test_transact_write_refuses_two_operations_on_one_item(dyn: Aws) -> None:
    await seed(dyn)
    response = await write(
        dyn,
        [
            {"Delete": {"TableName": "dyn-ledger", "Key": {"id": {"S": "a"}}}},
            {"Delete": {"TableName": "dyn-ledger", "Key": {"id": {"S": "a"}}}},
        ],
    )
    assert response.status_code == 400
    assert "multiple operations on one item" in response.json()["message"]
    assert await balance_of(dyn, "a") == {"N": "10"}


async def test_transact_write_refuses_more_than_four_megabytes(dyn: Aws) -> None:
    await seed(dyn)
    blob = "x" * (50 * 1024)
    items = [
        {
            "Put": {
                "TableName": "dyn-ledger",
                "Item": {"id": {"S": f"big-{n}"}, "blob": {"S": blob}},
            }
        }
        for n in range(90)
    ]
    response = await write(dyn, items)
    assert response.status_code == 400
    assert "more than 4 MB" in response.json()["message"]


async def test_a_transaction_needs_between_one_and_a_hundred_items(dyn: Aws) -> None:
    await seed(dyn)
    one = {"Delete": {"TableName": "dyn-ledger", "Key": {"id": {"S": "zz"}}}}
    response = await write(dyn, [one] * 101)
    assert response.status_code == 400
    assert "between 1 and 100" in response.json()["message"]


async def test_an_update_and_a_condition_need_their_expression(dyn: Aws) -> None:
    await seed(dyn)
    update_only = await write(
        dyn,
        [{"Update": {"TableName": "dyn-ledger", "Key": {"id": {"S": "a"}}}}],
    )
    assert update_only.status_code == 400
    check_only = await write(
        dyn,
        [{"ConditionCheck": {"TableName": "dyn-ledger", "Key": {"id": {"S": "a"}}}}],
    )
    assert check_only.status_code == 400


async def test_an_update_that_breaks_the_item_is_refused(dyn: Aws) -> None:
    await seed(dyn)
    response = await write(
        dyn,
        [
            {
                "Update": {
                    "TableName": "dyn-ledger",
                    "Key": {"id": {"S": "a"}},
                    "UpdateExpression": "SET balance = :v",
                    "ExpressionAttributeValues": {":v": {"N": "1e200"}},
                }
            }
        ],
    )
    assert response.status_code == 400
    assert await balance_of(dyn, "a") == {"N": "10"}


async def test_a_put_with_a_bad_item_is_refused(dyn: Aws) -> None:
    await seed(dyn)
    response = await write(
        dyn,
        [{"Put": {"TableName": "dyn-ledger", "Item": {"balance": {"N": "1"}}}}],
    )
    assert response.status_code == 400


async def test_the_same_token_gives_the_first_answer(dyn: Aws) -> None:
    await seed(dyn)
    items = [
        {"Put": {"TableName": "dyn-ledger", "Item": {"id": {"S": "t"}, "balance": {"N": "1"}}}}
    ]
    first = await write(dyn, items, ClientRequestToken="token-0001")
    again = await write(dyn, items, ClientRequestToken="token-0001")
    assert first.status_code == 200
    assert again.json() == first.json()


async def test_the_same_token_with_another_request_is_a_mismatch(dyn: Aws) -> None:
    await seed(dyn)
    first = [
        {"Put": {"TableName": "dyn-ledger", "Item": {"id": {"S": "u"}, "balance": {"N": "1"}}}}
    ]
    other = [
        {"Put": {"TableName": "dyn-ledger", "Item": {"id": {"S": "u"}, "balance": {"N": "2"}}}}
    ]
    assert (await write(dyn, first, ClientRequestToken="token-0002")).status_code == 200
    clash = await write(dyn, other, ClientRequestToken="token-0002")
    assert clash.status_code == 400
    assert clash.json()["__type"].endswith("IdempotentParameterMismatchException")


async def test_an_expired_token_runs_the_request_again(dyn: Aws, cloud: FastAPI) -> None:
    await seed(dyn)
    delete_a = [{"Delete": {"TableName": "dyn-ledger", "Key": {"id": {"S": "a"}}}}]
    assert (await write(dyn, delete_a, ClientRequestToken="token-0003")).status_code == 200
    put_back = [
        {"Put": {"TableName": "dyn-ledger", "Item": {"id": {"S": "a"}, "balance": {"N": "4"}}}}
    ]
    async with cloud.state.sessions.begin() as session:
        await session.execute(
            update(DynamoToken).values(created_at=datetime.now(UTC) - timedelta(days=1))
        )
    again = await write(dyn, put_back, ClientRequestToken="token-0003")
    assert again.status_code == 200
    assert await balance_of(dyn, "a") == {"N": "4"}
