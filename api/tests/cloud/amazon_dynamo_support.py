"""Helpers shared by the DynamoDB test modules: one call over the server's own route, and a table
creation with the key it names. The fixtures stay in each test module."""

import json
from typing import Any

import httpx
from sqlalchemy import select

from app.cloud.data.tables_amazon import DynamoTable

from .conftest import Aws

TARGET = "DynamoDB_20120810."
STREAMS = "DynamoDBStreams_20120810."
JSON = "application/x-amz-json-1.0"


async def call(aws: Aws, operation: str, target: str = TARGET, **params: Any) -> httpx.Response:
    body = json.dumps(params).encode()
    headers = {"x-amz-target": target + operation, "content-type": JSON}
    return await aws.send("POST", "/", body, headers, "dynamodb")


async def create(
    aws: Aws,
    name: str,
    hash_name: str = "id",
    hash_type: str = "S",
    range_name: str | None = None,
    range_type: str = "S",
    **extra: Any,
) -> dict:
    keys = [{"AttributeName": hash_name, "KeyType": "HASH"}]
    defs = [{"AttributeName": hash_name, "AttributeType": hash_type}]
    if range_name:
        keys.append({"AttributeName": range_name, "KeyType": "RANGE"})
        defs.append({"AttributeName": range_name, "AttributeType": range_type})
    response = await call(
        aws,
        "CreateTable",
        TableName=name,
        KeySchema=keys,
        AttributeDefinitions=defs,
        BillingMode="PAY_PER_REQUEST",
        **extra,
    )
    assert response.status_code == 200, response.text
    return response.json()


async def set_pitr_start(session: Any, name: str, started: Any) -> None:
    """Moves a table's point-in-time history start back, so a test can restore into the past."""
    table = (
        await session.execute(select(DynamoTable).where(DynamoTable.name == name))
    ).scalar_one()
    table.pitr_started = started
