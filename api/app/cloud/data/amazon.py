"""Amazon DynamoDB and DynamoDB Streams: `X-Amz-Target: DynamoDB_20120810.<Operation>` and
`DynamoDBStreams_20120810.<Operation>`, JSON protocol, signed with Signature Version 4 for the
service `dynamodb`.

The operations are in the amazon_*.py modules of this package. What this server refuses is in
amazon_refused.py, with the reason in a plain sentence. A call is checked for its signature first,
then run in one transaction; a success answers 200 with the output as JSON, and a refusal answers
DynamoDB's own error body: `__type` and `message`.
"""

import json
import zlib
from collections.abc import Awaitable, Callable, Mapping
from typing import Any

from starlette.responses import Response

from app.cloud import auth
from app.cloud.call import Call, Refused
from app.cloud.data import amazon_backup as backup
from app.cloud.data import amazon_batch as batch
from app.cloud.data import amazon_control as control
from app.cloud.data import amazon_files as files
from app.cloud.data import amazon_items as items
from app.cloud.data import amazon_partiql as partiql
from app.cloud.data import amazon_read as read
from app.cloud.data import amazon_streams as streams
from app.cloud.data import amazon_tables as tables
from app.cloud.data import amazon_txn as txn
from app.cloud.data.amazon_common import Ask, Body, Detailed
from app.cloud.data.amazon_refused import refused_operation
from app.cloud.data.settings_amazon import dynamo_settings

TARGET = "DynamoDB_20120810."
STREAMS_TARGET = "DynamoDBStreams_20120810."
SERVICE = "dynamodb"
JSON_TYPE = "application/x-amz-json-1.0"
NAMESPACE = "com.amazonaws.dynamodb.v20120810#"
INTERNAL = Refused("InternalServerError", "The server failed. Try again.", 500)
STORE = Refused("ValidationException", "A value holds a character that cannot be stored.", 400)
Handler = Callable[[Ask], Awaitable[Body]]

OPERATIONS: dict[str, Handler] = {
    "GetItem": items.get_item,
    "PutItem": items.put_item,
    "UpdateItem": items.update_item,
    "DeleteItem": items.delete_item,
    "Query": read.query,
    "Scan": read.scan,
    "BatchGetItem": batch.batch_get_item,
    "BatchWriteItem": batch.batch_write_item,
    "TransactGetItems": txn.transact_get_items,
    "TransactWriteItems": txn.transact_write_items,
    "ExecuteStatement": partiql.execute_statement,
    "BatchExecuteStatement": partiql.batch_execute_statement,
    "ExecuteTransaction": partiql.execute_transaction,
    "CreateTable": tables.create_table,
    "UpdateTable": tables.update_table,
    "DeleteTable": tables.delete_table,
    "DescribeTable": tables.describe_table,
    "ListTables": tables.list_tables,
    "DescribeLimits": control.describe_limits,
    "DescribeEndpoints": control.describe_endpoints,
    "DescribeTimeToLive": control.describe_time_to_live,
    "UpdateTimeToLive": control.update_time_to_live,
    "DescribeContinuousBackups": control.describe_continuous_backups,
    "UpdateContinuousBackups": control.update_continuous_backups,
    "DescribeContributorInsights": control.describe_contributor_insights,
    "ListContributorInsights": control.list_contributor_insights,
    "DescribeTableReplicaAutoScaling": control.describe_replica_auto_scaling,
    "DescribeKinesisStreamingDestination": control.describe_kinesis,
    "TagResource": control.tag_resource,
    "UntagResource": control.untag_resource,
    "ListTagsOfResource": control.list_tags_of_resource,
    "PutResourcePolicy": control.put_resource_policy,
    "GetResourcePolicy": control.get_resource_policy,
    "DeleteResourcePolicy": control.delete_resource_policy,
    "CreateBackup": backup.create_backup,
    "DescribeBackup": backup.describe_backup,
    "DeleteBackup": backup.delete_backup,
    "ListBackups": backup.list_backups,
    "RestoreTableFromBackup": backup.restore_from_backup,
    "RestoreTableToPointInTime": backup.restore_to_point,
    "ExportTableToPointInTime": files.export_table,
    "DescribeExport": files.describe_export,
    "ListExports": files.list_exports,
    "ImportTable": files.import_table,
    "DescribeImport": files.describe_import,
    "ListImports": files.list_imports,
    "DescribeBulkOperation": control.describe_bulk,
    "CancelBulkOperation": control.cancel_bulk,
    "ListBulkOperations": control.list_bulk,
    "DescribeGlobalTable": control.describe_global_table,
    "DescribeGlobalTableSettings": control.describe_global_table,
    "ListGlobalTables": control.list_global_tables,
}

STREAM_OPERATIONS: dict[str, Handler] = {
    "DescribeStream": streams.describe_stream,
    "GetShardIterator": streams.get_shard_iterator,
    "GetRecords": streams.get_records,
    "ListStreams": streams.list_streams,
}


def matches(raw_path: str, query: str, headers: Mapping[str, str]) -> bool:
    target = headers.get("x-amz-target", "")
    return target.startswith(TARGET) or target.startswith(STREAMS_TARGET)


def _params(body: bytes) -> dict[str, Any]:
    if not body.strip():
        return {}
    try:
        data: object = json.loads(body)
    except (ValueError, RecursionError):
        data = None
    if not isinstance(data, dict):
        raise Refused("SerializationException", "The request body is not a JSON object.", 400)
    return data


async def answer(call: Call) -> Response:
    # Refused before the sign-in: a switched-off service says so to anyone who calls it.
    if not dynamo_settings().enabled:
        raise Refused(
            "ServiceUnavailable",
            "DynamoDB is switched off on this server. Set DYNAMO_ENABLED to true.",
            503,
        )
    caller = await auth.amazon_caller(call, SERVICE)
    target = call.request.headers.get("x-amz-target", "")
    if target.startswith(STREAMS_TARGET):
        name, table = target[len(STREAMS_TARGET) :], STREAM_OPERATIONS
    else:
        name, table = target[len(TARGET) :], OPERATIONS
    refused = refused_operation(name)
    if refused is not None:
        raise refused
    handler = table.get(name)
    if handler is None:
        raise Refused("UnknownOperationException", "Unknown operation", 400)
    result = await handler(Ask(call, caller, _params(call.request.body)))
    text = json.dumps(result, separators=(",", ":"), default=str)
    headers = {
        "x-amzn-requestid": call.request.request_id,
        "x-amz-crc32": str(zlib.crc32(text.encode()) & 0xFFFFFFFF),
    }
    return Response(text, 200, headers=headers, media_type=JSON_TYPE)


def render(refused: Refused, request_id: str) -> Response:
    body: dict[str, Any] = {"__type": NAMESPACE + refused.code, "message": refused.message}
    if isinstance(refused, Detailed):
        body |= refused.fields
    headers = {"x-amzn-requestid": request_id}
    return Response(json.dumps(body), refused.status, headers=headers, media_type=JSON_TYPE)
