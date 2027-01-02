"""Work requests of Oracle's SQL part.

Each change writes one row, already SUCCEEDED, and answers with its id in `opc-work-request-id`.
So a work request is never running: its logs and errors are empty, and cancelling one is refused.
"""

from typing import Any

from starlette.responses import Response

from app.cloud.auth import Caller
from app.cloud.call import Call, Refused
from app.cloud.sql import oracle_render as render
from app.cloud.sql import oracle_rows as rows
from app.cloud.sql import oracle_shape as shape
from app.cloud.sql.tables_oracle import SqlWorkRequest


async def record(call: Call, scope: str, operation: str, resource: str) -> str:
    """Writes the row of one change and returns its work request OCID."""
    row = SqlWorkRequest(
        scope=scope,
        operation=operation,
        resource=resource,
        status="SUCCEEDED",
        created_at=call.now,
    )
    call.session.add(row)
    await call.session.flush()
    return shape.ocid("work", row.id)


async def _one(call: Call, caller: Caller, value: str) -> SqlWorkRequest:
    row = await call.session.get(SqlWorkRequest, shape.row_number("work", value))
    # A key with no prefix sees no names, so it sees no work request either.
    if row is None or caller.sql_prefix is None:
        raise shape.MISSING
    return row


async def list_work_requests(call: Call, caller: Caller) -> Response:
    query = shape.query_of(call.request.query)
    scope = shape.text(query, "compartmentId", required=True)
    clauses: list[Any] = [SqlWorkRequest.scope == scope, rows.visible(SqlWorkRequest, caller)]
    found, token = await rows.page(call, SqlWorkRequest, clauses, query)
    return render.reply(call, [render.work(row) for row in found], next_page=token)


async def get_work_request(call: Call, caller: Caller, value: str) -> Response:
    return render.reply(call, render.work(await _one(call, caller, value)))


async def work_logs(call: Call, caller: Caller, value: str) -> Response:
    await _one(call, caller, value)
    return render.reply(call, [])


async def work_errors(call: Call, caller: Caller, value: str) -> Response:
    await _one(call, caller, value)
    return render.reply(call, [])


async def cancel_work_request(call: Call, caller: Caller, value: str) -> Response:
    await _one(call, caller, value)
    raise Refused("IncorrectState", "The work request has already finished.", 409)
