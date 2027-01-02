"""DynamoDB Streams: the change feed of a table. One shard per stream, open and never split.

Each change the store writes adds one record, and its id is the sequence number, so the order of
the records is the order of their ids. A shard iterator is a signed token (app/cloud/tokens.py)
that names the stream and the last sequence number read. Records older than the stream's
retention are removed by the sweep in amazon_sweep.py; an iterator that points before them is
refused as trimmed.
"""

import re
import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import func, select

from app.cloud import tokens
from app.cloud.auth import server_secret
from app.cloud.call import Refused
from app.cloud.data.amazon_common import Ask, Body, epoch_time, int_param, text_param
from app.cloud.data.amazon_expr import invalid
from app.cloud.data.tables_amazon import DynamoStream, DynamoStreamRecord, DynamoTable

TOKEN_CLOUD = "dynamo-stream"
SHARD_PREFIX = "shardId-00000000000000000000-"
ITERATOR_TYPES = (
    "TRIM_HORIZON",
    "LATEST",
    "AT_SEQUENCE_NUMBER",
    "AFTER_SEQUENCE_NUMBER",
    "AT_TIMESTAMP",
)
MAX_RECORDS = 1000
# Ascii digits only: str.isdigit() also accepts other digits that int() then refuses.
SEQUENCE = re.compile(r"[0-9]+")


def epoch(when: datetime) -> float:
    return when.timestamp()


def _stream_arn(ask: Ask, table: str, label: str) -> str:
    return f"arn:aws:dynamodb:{ask.region}:{ask.account}:table/{table}/stream/{label}"


def _parse_arn(ask: Ask, arn: str) -> tuple[str, str]:
    prefix = f"arn:aws:dynamodb:{ask.region}:{ask.account}:table/"
    if not arn.startswith(prefix) or "/stream/" not in arn:
        raise invalid("The given stream ARN is not valid")
    table, _, label = arn[len(prefix) :].partition("/stream/")
    return table, label


async def _stream_of(ask: Ask, arn: str) -> tuple[DynamoStream, DynamoTable]:
    table_name, label = _parse_arn(ask, arn)
    if not ask.caller.may_use_table(table_name):
        raise Refused("AccessDeniedException", "Access denied.", 400)
    found = await ask.session.execute(
        select(DynamoStream, DynamoTable)
        .join(DynamoTable, DynamoTable.id == DynamoStream.table_id)
        .where(DynamoStream.label == label, DynamoTable.name == table_name)
    )
    row = found.first()
    if row is None:
        raise Refused("ResourceNotFoundException", "Requested resource not found", 400)
    return row[0], row[1]


async def list_streams(ask: Ask) -> Body:
    limit = int_param(ask.params, "Limit", 1, 100) or 100
    query = (
        select(DynamoStream, DynamoTable)
        .join(DynamoTable, DynamoTable.id == DynamoStream.table_id)
        .order_by(DynamoStream.id)
    )
    prefix = ask.caller.table_prefix
    if prefix is None:
        return {"Streams": []}
    query = query.where(DynamoTable.name.startswith(prefix, autoescape=True))
    name = text_param(ask.params, "TableName", low=3, high=255)
    if name is not None:
        query = query.where(DynamoTable.name == name)
    start = text_param(ask.params, "ExclusiveStartStreamArn", low=1, high=1024)
    if start is not None:
        stream, _ = await _stream_of(ask, start)
        query = query.where(DynamoStream.id > stream.id)
    found = list((await ask.session.execute(query.limit(limit + 1))).all())
    body: Body = {
        "Streams": [
            {
                "StreamArn": _stream_arn(ask, table.name, stream.label),
                "TableName": table.name,
                "StreamLabel": stream.label,
            }
            for stream, table in found[:limit]
        ]
    }
    if len(found) > limit:
        stream = found[limit - 1][0]
        table = found[limit - 1][1]
        body["LastEvaluatedStreamArn"] = _stream_arn(ask, table.name, stream.label)
    return body


async def describe_stream(ask: Ask) -> Body:
    arn = text_param(ask.params, "StreamArn", required=True, low=37, high=1024) or ""
    stream, table = await _stream_of(ask, arn)
    first = await ask.session.execute(
        select(func.min(DynamoStreamRecord.id)).where(DynamoStreamRecord.stream_id == stream.id)
    )
    starting = first.scalar_one()
    status = (
        "ENABLED" if table.stream_enabled and table.stream_label == stream.label else ("DISABLED")
    )
    shard = {
        "ShardId": SHARD_PREFIX + str(stream.id).zfill(8),
        "SequenceNumberRange": {"StartingSequenceNumber": str(starting or 0).zfill(21)},
    }
    return {
        "StreamDescription": {
            "StreamArn": arn,
            "StreamLabel": stream.label,
            "StreamStatus": status,
            "StreamViewType": stream.view_type,
            "CreationRequestDateTime": epoch(stream.created_at),
            "TableName": table.name,
            "KeySchema": table.key_schema,
            "Shards": [shard],
        }
    }


async def get_shard_iterator(ask: Ask) -> Body:
    arn = text_param(ask.params, "StreamArn", required=True, low=37, high=1024) or ""
    stream, _ = await _stream_of(ask, arn)
    shard = text_param(ask.params, "ShardId", required=True, low=1, high=256) or ""
    if shard != SHARD_PREFIX + str(stream.id).zfill(8):
        raise Refused("ResourceNotFoundException", "Shard not found", 400)
    kind = ask.params.get("ShardIteratorType")
    if kind not in ITERATOR_TYPES:
        raise invalid("Unsupported ShardIteratorType")
    after = await _position(ask, stream, kind)
    token = tokens.issue(
        server_secret(ask.settings), TOKEN_CLOUD, {"stream": stream.id, "after": after}, ask.now
    )
    return {"ShardIterator": token}


async def _position(ask: Ask, stream: DynamoStream, kind: str) -> int:
    """The id of the last record already read, so the next read starts after it."""
    if kind == "TRIM_HORIZON":
        return 0
    if kind == "LATEST":
        last = await ask.session.execute(
            select(func.max(DynamoStreamRecord.id)).where(DynamoStreamRecord.stream_id == stream.id)
        )
        return last.scalar_one() or 0
    if kind == "AT_TIMESTAMP":
        at = epoch_time(ask.params.get("Timestamp"))
        before = await ask.session.execute(
            select(func.max(DynamoStreamRecord.id)).where(
                DynamoStreamRecord.stream_id == stream.id, DynamoStreamRecord.created_at < at
            )
        )
        return before.scalar_one() or 0
    sequence = text_param(ask.params, "SequenceNumber", required=True, low=1, high=40)
    if sequence is None or SEQUENCE.fullmatch(sequence) is None:
        raise invalid("SequenceNumber is required for this iterator type")
    number = int(sequence)
    return number - 1 if kind == "AT_SEQUENCE_NUMBER" else number


async def get_records(ask: Ask) -> Body:
    token = text_param(ask.params, "ShardIterator", required=True, low=1, high=2048) or ""
    try:
        claims = tokens.check(server_secret(ask.settings), token, TOKEN_CLOUD, ask.now)
    except tokens.TokenError:
        raise Refused("ExpiredIteratorException", "The shard iterator has expired", 400) from None
    stream = await ask.session.get(DynamoStream, int(claims["stream"]))
    if stream is None:
        raise Refused("ResourceNotFoundException", "Requested resource not found", 400)
    table = await ask.session.get(DynamoTable, stream.table_id)
    if table is None or not ask.caller.may_use_table(table.name):
        raise Refused("ResourceNotFoundException", "Requested resource not found", 400)
    after = int(claims["after"])
    limit = int_param(ask.params, "Limit", 1, MAX_RECORDS) or MAX_RECORDS
    oldest = await ask.session.execute(
        select(func.min(DynamoStreamRecord.id)).where(DynamoStreamRecord.stream_id == stream.id)
    )
    first = oldest.scalar_one()
    if first is not None and after + 1 < first and after > 0:
        raise Refused("TrimmedDataAccessException", "The requested data has been trimmed", 400)
    found = await ask.session.execute(
        select(DynamoStreamRecord)
        .where(DynamoStreamRecord.stream_id == stream.id, DynamoStreamRecord.id > after)
        .order_by(DynamoStreamRecord.id)
        .limit(limit)
    )
    records = list(found.scalars())
    body: Body = {"Records": [_record(ask, stream, table, row) for row in records]}
    last = records[-1].id if records else after
    body["NextShardIterator"] = tokens.issue(
        server_secret(ask.settings), TOKEN_CLOUD, {"stream": stream.id, "after": last}, ask.now
    )
    return body


def _record(
    ask: Ask, stream: DynamoStream, table: DynamoTable, row: DynamoStreamRecord
) -> dict[str, Any]:
    image: dict[str, Any] = {
        "ApproximateCreationDateTime": epoch(row.created_at),
        "Keys": row.keys,
        "SequenceNumber": str(row.id).zfill(21),
        "SizeBytes": row.size,
        "StreamViewType": stream.view_type,
    }
    if row.new_image is not None:
        image["NewImage"] = row.new_image
    if row.old_image is not None:
        image["OldImage"] = row.old_image
    record: dict[str, Any] = {
        "eventID": str(uuid.uuid5(uuid.NAMESPACE_URL, f"{stream.label}/{row.id}")),
        "eventName": row.event,
        "eventVersion": "1.1",
        "eventSource": "aws:dynamodb",
        "awsRegion": ask.region,
        "dynamodb": image,
    }
    if row.service:
        record["userIdentity"] = {"Type": "Service", "PrincipalId": "dynamodb.amazonaws.com"}
    return record
