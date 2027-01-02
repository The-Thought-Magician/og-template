"""The Borneo client's binary protocol at `/V2/nosql/data`: a serial version, then one NSON map with
a header (`h`: op code, table name, version) and a payload (`p`).

The answer is always HTTP 200 with an NSON map. A refusal is the map `{"e": code, "x": text}`,
because the client reads the code from the map and not from the status. Each operation runs in a
savepoint, so a refused call undoes its own writes and the rest of the transaction is kept.
"""

import struct
from collections.abc import Awaitable, Callable
from typing import Any

from starlette.responses import Response

from app.cloud.call import Call, Refused
from app.cloud.data import oracle_borneo_query as query_ops
from app.cloud.data import oracle_borneo_rows as row_ops
from app.cloud.data import oracle_borneo_tables as table_ops
from app.cloud.data.oracle_borneo_codes import (
    CONTENT_TYPE,
    HEADER_VERSION,
    NUMBERS,
    OP_ADD_REPLICA,
    OP_DELETE,
    OP_DELETE_IF_VERSION,
    OP_DROP_REPLICA,
    OP_GET,
    OP_GET_INDEXES,
    OP_GET_TABLE,
    OP_GET_TABLE_USAGE,
    OP_INDEX_SCAN,
    OP_LIST_TABLES,
    OP_MULTI_DELETE,
    OP_PREPARE,
    OP_PUT,
    OP_PUT_IF_ABSENT,
    OP_PUT_IF_PRESENT,
    OP_PUT_IF_VERSION,
    OP_QUERY,
    OP_REPLICA_STATS,
    OP_SCAN,
    OP_SYSTEM_REQUEST,
    OP_SYSTEM_STATUS,
    OP_TABLE_REQUEST,
    OP_WRITE_MULTIPLE,
    OPERATION_NOT_SUPPORTED,
    SERIAL_VERSION,
    UNKNOWN_ERROR,
    UNKNOWN_OPERATION,
    UNSUPPORTED_PROTOCOL,
    BorneoError,
    Frame,
)
from app.cloud.data.oracle_nson import NsonError, Reader, encode
from app.cloud.data.oracle_tables import Who

Handler = Callable[[Frame], Awaitable[dict[str, Any]]]

BAD_PROTOCOL_MESSAGE = 17
REPLICA_SENTENCE = "Replicas in other regions cannot run on one machine; use the cloud for them."
SYSTEM_SENTENCE = "Admin system requests are not built; use the table and query calls instead."
OLD_SENTENCE = "This older operation is not built; send the table request instead."
SCAN_SENTENCE = "Scans of the old protocol are not built; use a query instead."

HANDLERS: dict[int, Handler] = {
    OP_DELETE: row_ops.delete,
    OP_DELETE_IF_VERSION: row_ops.delete,
    OP_GET: row_ops.get,
    OP_PUT: row_ops.put,
    OP_PUT_IF_ABSENT: row_ops.put,
    OP_PUT_IF_PRESENT: row_ops.put,
    OP_PUT_IF_VERSION: row_ops.put,
    OP_MULTI_DELETE: row_ops.multi_delete,
    OP_WRITE_MULTIPLE: row_ops.write_multiple,
    OP_QUERY: query_ops.query,
    OP_PREPARE: query_ops.prepare,
    OP_GET_TABLE: table_ops.get_table,
    OP_GET_INDEXES: table_ops.get_indexes,
    OP_GET_TABLE_USAGE: table_ops.table_usage,
    OP_LIST_TABLES: table_ops.list_tables,
    OP_TABLE_REQUEST: table_ops.table_request,
}
# Ops the cloud has that this machine cannot run, with the sentence the client shows.
REFUSED: dict[int, str] = {
    OP_SCAN: SCAN_SENTENCE,
    OP_INDEX_SCAN: SCAN_SENTENCE,
    **dict.fromkeys(range(18, 23), OLD_SENTENCE),
    OP_SYSTEM_REQUEST: SYSTEM_SENTENCE,
    OP_SYSTEM_STATUS: SYSTEM_SENTENCE,
    OP_ADD_REPLICA: REPLICA_SENTENCE,
    OP_DROP_REPLICA: REPLICA_SENTENCE,
    OP_REPLICA_STATS: REPLICA_SENTENCE,
}


def _failure(number: int, sentence: str) -> dict[str, Any]:
    return {"e": number, "x": sentence}


def _reply(body: dict[str, Any], request_id: str) -> Response:
    return Response(
        encode(body), 200, headers={"opc-request-id": request_id}, media_type=CONTENT_TYPE
    )


def _parse(data: bytes) -> tuple[int, int, int, str | None, dict[str, Any]]:
    """Reads the serial version, the header version, the op code, the table name and the payload."""
    if len(data) < 2:
        raise NsonError("The message is too short to hold its serial version.")
    serial = struct.unpack(">h", data[:2])[0]
    reader = Reader(data, 2)
    message = reader.value()
    if not reader.done():
        raise NsonError("The message has bytes after its end.")
    if not isinstance(message, dict) or not isinstance(message.get("h"), dict):
        raise NsonError("The message has no header map.")
    header = message["h"]
    payload = message.get("p", {})
    if not isinstance(payload, dict):
        raise NsonError("The payload is not a map.")
    op = header.get("o")
    if not isinstance(op, int) or isinstance(op, bool):
        raise NsonError("The header has no operation code.")
    table = header.get("n")
    if table is not None and not isinstance(table, str):
        raise NsonError("The table name in the header is not text.")
    return serial, header.get("v", HEADER_VERSION), op, table, payload


async def _run(frame: Frame) -> dict[str, Any]:
    """Runs one operation in a savepoint, so a refusal undoes only that operation's writes."""
    handler = HANDLERS.get(frame.op)
    if handler is None:
        raise BorneoError(UNKNOWN_OPERATION, "There is no operation with that code.")
    async with frame.session.begin_nested():
        return await handler(frame)


async def answer(call: Call, who: Who) -> Response:
    """The reply to one Borneo request. Any refusal becomes a map with its client error number."""
    request_id = call.request.request_id
    compartment = call.request.headers.get("x-nosql-compartment-id")
    try:
        serial, version, op, table, payload = _parse(call.request.body)
        if serial != SERIAL_VERSION or version != HEADER_VERSION:
            raise BorneoError(UNSUPPORTED_PROTOCOL, "This machine speaks serial version 4 only.")
        if op in REFUSED:
            raise BorneoError(OPERATION_NOT_SUPPORTED, REFUSED[op])
        body = {"e": 0, **await _run(Frame(who, op, table, compartment, payload))}
    except BorneoError as error:
        body = _failure(error.number, error.sentence)
    except NsonError as error:
        body = _failure(BAD_PROTOCOL_MESSAGE, str(error))
    except Refused as refused:
        body = _failure(NUMBERS.get(refused.code, UNKNOWN_ERROR), refused.message)
    return _reply(body, request_id)
