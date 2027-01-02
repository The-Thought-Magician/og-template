"""Oracle Functions applications: create, get, list, update, move to another compartment and delete.

A name the key may not use is refused at create, and an application the key may not use is missing.
Creating an application takes a lock for the limit, so two parallel creates cannot both pass it.
"""

from typing import Any

from sqlalchemy import func, select
from starlette.responses import Response

from app.cloud.auth import Caller
from app.cloud.call import Call, Refused
from app.cloud.compute import oracle_functions_rows as rows
from app.cloud.compute import oracle_functions_shape as shape
from app.cloud.compute.access import may_use
from app.cloud.compute.tables_oracle_functions import OracleFunction, OracleFunctionApp

# The lock key of the application limit, taken for the length of the create's transaction.
LIMIT_LOCK = 7_120_001
UPDATE_FIELDS = {
    "config",
    "networkSecurityGroupIds",
    "syslogUrl",
    "traceConfig",
    "logging",
    "freeformTags",
    "definedTags",
    "imagePolicyConfig",
    "securityAttributes",
}


async def create_app(call: Call, caller: Caller) -> Response:
    body = shape.body_object(call.request.body)
    compartment = shape.compartment_of(body.get("compartmentId"))
    name = shape.text_of(body.get("displayName"), "displayName")
    if not may_use(caller.function_prefix, name):
        raise rows.NOT_ALLOWED
    fields = shape.application_fields(body)
    await call.session.execute(select(func.pg_advisory_xact_lock(LIMIT_LOCK)))
    await _check_limit(call)
    row = OracleFunctionApp(
        id=shape.new_id(shape.APP_OCID),
        compartment_id=compartment,
        display_name=name,
        lifecycle_state="ACTIVE",
        body=fields,
        time_created=call.now,
        time_updated=call.now,
    )
    call.session.add(row)
    await call.session.flush()
    work = rows.record_work(call, "CREATE_APPLICATION", compartment, row.id)
    return rows.reply(call, shape.app_json(row), headers={"opc-work-request-id": work})


async def _check_limit(call: Call) -> None:
    live = (
        select(func.count())
        .select_from(OracleFunctionApp)
        .where(OracleFunctionApp.lifecycle_state != rows.DELETED)
    )
    if (
        int((await call.session.execute(live)).scalar_one())
        >= rows.settings().oracle_functions_max_apps
    ):
        raise Refused(
            "LimitExceeded", "This server holds its limit of applications; delete one first.", 409
        )


async def get_app(call: Call, caller: Caller, app_id: str) -> Response:
    row = await rows.load_app(call, caller, app_id)
    return rows.reply(call, shape.app_json(row))


async def list_apps(call: Call, caller: Caller) -> Response:
    query = rows.query_of(call)
    compartment = shape.compartment_of(query.get("compartmentId"))
    found = await call.session.scalars(
        select(OracleFunctionApp).where(OracleFunctionApp.compartment_id == compartment)
    )
    items = [row for row in found if _listed(row, caller, query)]
    page, token = rows.paged(call, query, "list_applications", rows.sorted_rows(items, query))
    body = [shape.app_json(row) for row in page]
    return rows.reply(call, body, headers=rows.next_headers(token))


def _listed(row: OracleFunctionApp, caller: Caller, query: dict[str, str]) -> bool:
    if not may_use(caller.function_prefix, row.display_name):
        return False
    state = query.get("lifecycleState")
    if state is not None:
        if row.lifecycle_state != state:
            return False
    elif row.lifecycle_state == rows.DELETED:
        return False
    return query.get("displayName") in (None, row.display_name) and query.get("id") in (
        None,
        row.id,
    )


async def update_app(call: Call, caller: Caller, app_id: str) -> Response:
    row = await rows.load_app(call, caller, app_id, lock=True)
    body = shape.body_object(call.request.body)
    shape.unknown_fields(body, UPDATE_FIELDS, "an application update")
    # Absent fields keep their stored value; the merged object is checked as a whole.
    fields = shape.application_fields(_as_request(row.body) | body)
    row.body = fields
    row.time_updated = call.now
    work = rows.record_work(call, "UPDATE_APPLICATION", row.compartment_id, row.id)
    return rows.reply(call, shape.app_json(row), headers={"opc-work-request-id": work})


def _as_request(stored: dict[str, Any]) -> dict[str, Any]:
    """The stored fields in the names the cloud uses for them, so a merge sends them back as
    sent."""
    keys = ("config", "shape", "freeformTags", "definedTags", "imagePolicyConfig", "traceConfig")
    return {key: stored[key] for key in keys if key in stored}


async def change_compartment(call: Call, caller: Caller, app_id: str) -> Response:
    row = await rows.load_app(call, caller, app_id, lock=True)
    body = shape.body_object(call.request.body)
    compartment = shape.compartment_of(body.get("compartmentId"))
    row.compartment_id = compartment
    row.time_updated = call.now
    functions = await call.session.scalars(
        select(OracleFunction).where(OracleFunction.application_id == row.id)
    )
    for function in functions:
        function.body = function.body | {"compartmentId": compartment}
    work = rows.record_work(call, "CHANGE_APPLICATION_COMPARTMENT", compartment, row.id)
    return rows.reply(call, shape.app_json(row), headers={"opc-work-request-id": work})


async def delete_app(call: Call, caller: Caller, app_id: str) -> Response:
    row = await rows.load_app(call, caller, app_id, lock=True)
    live = (
        select(func.count())
        .select_from(OracleFunction)
        .where(
            OracleFunction.application_id == row.id, OracleFunction.lifecycle_state != rows.DELETED
        )
    )
    if await call.session.scalar(live):
        # Not confirmed: the cloud may delete the functions with the application instead.
        raise Refused("Conflict", "The application still has functions; delete them first.", 409)
    row.lifecycle_state = rows.DELETED
    row.time_updated = call.now
    work = rows.record_work(call, "DELETE_APPLICATION", row.compartment_id, row.id)
    return rows.empty(call, 202, {"opc-work-request-id": work})
