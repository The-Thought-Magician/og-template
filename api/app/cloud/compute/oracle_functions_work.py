"""Oracle Functions work requests. Every change here finishes in the call that made it, so a work
request
is always SUCCEEDED, and cancelling one is refused. A key sees a work request only for a name it may
use.
"""

from sqlalchemy import select
from starlette.responses import Response

from app.cloud.auth import Caller
from app.cloud.call import Call, Refused
from app.cloud.compute import oracle_functions_rows as rows
from app.cloud.compute import oracle_functions_shape as shape
from app.cloud.compute.access import may_use
from app.cloud.compute.tables_oracle_functions import (
    OracleFunction,
    OracleFunctionApp,
    OracleFunctionWork,
)


async def _visible(call: Call, caller: Caller, row: OracleFunctionWork) -> bool:
    model = OracleFunction if "fnfunc" in row.resource_id else OracleFunctionApp
    resource = await call.session.get(model, row.resource_id)
    return resource is not None and may_use(caller.function_prefix, resource.display_name)


async def _found(call: Call, caller: Caller, work_id: str) -> OracleFunctionWork:
    row = await call.session.get(OracleFunctionWork, work_id)
    if row is None or not await _visible(call, caller, row):
        raise rows.MISSING
    return row


async def list_work(call: Call, caller: Caller) -> Response:
    query = rows.query_of(call)
    compartment = shape.compartment_of(query.get("compartmentId"))
    found = await call.session.scalars(
        select(OracleFunctionWork)
        .where(OracleFunctionWork.compartment_id == compartment)
        .order_by(OracleFunctionWork.time_accepted, OracleFunctionWork.id)
    )
    items = [row for row in found if await _visible(call, caller, row)]
    page, token = rows.paged(call, query, "list_work_requests", items)
    return rows.reply(
        call, [shape.work_json(row) for row in page], headers=rows.next_headers(token)
    )


async def get_work(call: Call, caller: Caller, work_id: str) -> Response:
    row = await _found(call, caller, work_id)
    return rows.reply(call, shape.work_json(row))


async def work_errors(call: Call, caller: Caller, work_id: str) -> Response:
    await _found(call, caller, work_id)
    return rows.reply(call, [])


async def work_logs(call: Call, caller: Caller, work_id: str) -> Response:
    await _found(call, caller, work_id)
    return rows.reply(call, [])


async def cancel_work(call: Call, caller: Caller, work_id: str) -> Response:
    await _found(call, caller, work_id)
    raise Refused("Conflict", "The work request has finished, so it cannot be cancelled.", 409)
