# The cloud's client is not in the project, so its imports are not checked.
# pyright: reportMissingImports=false, reportMissingModuleSource=false
"""Runs the official AWS SDK for Python (boto3) DynamoDB client against a running server.

It prints each check that passed.

It is not part of the test run. Set these first, with the values `key add --cloud amazon
--dynamodb live-` printed:

    AWS_DYNAMODB_URL         the server address, for example http://127.0.0.1:8200
    AWS_ACCESS_KEY_ID        the key the server printed
    AWS_SECRET_ACCESS_KEY    its secret
    AWS_REGION               optional, the region the server signs for (us-east-1 by default)

Then run:
    uv run --with boto3 python tests/live/cloud_data_amazon.py
It makes and deletes its own tables, whose names start with "live-". The key must have the table
prefix "" (every name) or one that "live-" starts with.
"""

import os
import sys
import uuid
from collections.abc import Callable

import boto3
from botocore.exceptions import ClientError

PASSED: list[str] = []


def check(label: str, action: Callable[[], object]) -> None:
    try:
        action()
    except Exception as error:
        print(f"FAILED {label}: {type(error).__name__}: {error}")
        sys.exit(1)
    PASSED.append(label)
    print(f"passed {label}")


def main() -> None:
    url = os.environ["AWS_DYNAMODB_URL"]
    region = os.environ.get("AWS_REGION", "us-east-1")
    client = boto3.client("dynamodb", endpoint_url=url, region_name=region)
    resource = boto3.resource("dynamodb", endpoint_url=url, region_name=region)
    name = f"live-{uuid.uuid4().hex[:10]}"

    def create() -> None:
        client.create_table(
            TableName=name,
            KeySchema=[
                {"AttributeName": "pk", "KeyType": "HASH"},
                {"AttributeName": "sk", "KeyType": "RANGE"},
            ],
            AttributeDefinitions=[
                {"AttributeName": "pk", "AttributeType": "S"},
                {"AttributeName": "sk", "AttributeType": "N"},
            ],
            BillingMode="PAY_PER_REQUEST",
        )
        client.get_waiter("table_exists").wait(TableName=name)

    def put_and_get() -> None:
        table = resource.Table(name)
        table.put_item(Item={"pk": "a", "sk": 1, "note": "first"})
        got = table.get_item(Key={"pk": "a", "sk": 1})["Item"]
        assert got["note"] == "first", got

    def conditional_put_refused() -> None:
        table = resource.Table(name)
        try:
            table.put_item(
                Item={"pk": "a", "sk": 1}, ConditionExpression="attribute_not_exists(pk)"
            )
        except ClientError as error:
            assert error.response["Error"]["Code"] == "ConditionalCheckFailedException"
            return
        raise AssertionError("the condition was not checked")

    def query_in_order() -> None:
        table = resource.Table(name)
        for number in (2, 10, 3):
            table.put_item(Item={"pk": "b", "sk": number})
        items = table.query(
            KeyConditionExpression="pk = :p", ExpressionAttributeValues={":p": "b"}
        )["Items"]
        assert [int(item["sk"]) for item in items] == [2, 3, 10], items

    def update_returns_new() -> None:
        table = resource.Table(name)
        result = table.update_item(
            Key={"pk": "a", "sk": 1},
            UpdateExpression="SET note = :n",
            ExpressionAttributeValues={":n": "second"},
            ReturnValues="ALL_NEW",
        )
        assert result["Attributes"]["note"] == "second", result

    def transaction() -> None:
        client.transact_write_items(
            TransactItems=[
                {"Put": {"TableName": name, "Item": {"pk": {"S": "t"}, "sk": {"N": "1"}}}}
            ],
            ClientRequestToken=uuid.uuid4().hex,
        )

    def batch() -> None:
        resource.batch_get_item(RequestItems={name: {"Keys": [{"pk": "a", "sk": 1}]}})

    def cleanup() -> None:
        client.delete_table(TableName=name)

    check("create a table and wait for it", create)
    check("put an item and read it back", put_and_get)
    check("a false condition is refused with the cloud's error", conditional_put_refused)
    check("a query returns items in sort-key order", query_in_order)
    check("an update returns the new image", update_returns_new)
    check("a transaction with a token is written", transaction)
    check("a batch read is answered", batch)
    check("the table is deleted", cleanup)
    print(f"all {len(PASSED)} checks passed")


if __name__ == "__main__":
    main()
