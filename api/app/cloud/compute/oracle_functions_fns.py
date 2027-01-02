"""Oracle Functions functions: create, get, list, update and delete.

A function can only be a container image here, and creating one needs the container switch on, so
that a function the server accepts can run. A change takes the application's lock, so a delete of
the application and a create of its function cannot race.
"""

from sqlalchemy import func, select
from starlette.responses import Response

from app.cloud import auth
from app.cloud.auth import Caller
from app.cloud.call import Call, Refused
from app.cloud.compute import oracle_functions_invoke as invoke
from app.cloud.compute import oracle_functions_rows as rows
from app.cloud.compute import oracle_functions_shape as shape
from app.cloud.compute.access import may_use
from app.cloud.compute.tables_oracle_functions import OracleFunction

UPDATE_FUNCTION = {
    "memoryInMBs",
    "config",
    "timeoutInSeconds",
    "provisionedConcurrencyConfig",
    "detachedModeTimeoutInSeconds",
    "failureDestination",
    "successDestination",
    "traceConfig",
    "sourceDetails",
    "freeformTags",
    "definedTags",
}


def _endpoint(call: Call) -> str:
    """The address a client invokes through: this server's own address."""
    return auth.public_url(call.settings)


async def create_function(call: Call, caller: Caller) -> Response:
    body = shape.body_object(call.request.body)
    app_id = body.get("applicationId")
    if not isinstance(app_id, str):
        raise shape.invalid("applicationId must be an application OCID.")
    name = shape.text_of(body.get("displayName"), "displayName")
    app = await rows.load_app(call, caller, app_id, lock=True)
    if not may_use(caller.function_prefix, name):
        raise rows.NOT_ALLOWED
    if app.lifecycle_state != "ACTIVE":
        raise Refused("Conflict", "The application is not active, so it takes no functions.", 409)
    fields = shape.function_fields(body, None)
    invoke.require_containers()
    await _check_limit(call, app.id)
    fields["compartmentId"] = app.compartment_id
    row = OracleFunction(
        id=shape.new_id(shape.FUNCTION_OCID),
        application_id=app.id,
        display_name=name,
        lifecycle_state="ACTIVE",
        body=fields,
        time_created=call.now,
        time_updated=call.now,
    )
    call.session.add(row)
    await call.session.flush()
    work = rows.record_work(call, "CREATE_FUNCTION", app.compartment_id, row.id)
    return rows.reply(
        call, shape.function_json(row, _endpoint(call)), headers={"opc-work-request-id": work}
    )


async def _check_limit(call: Call, app_id: str) -> None:
    live = (
        select(func.count())
        .select_from(OracleFunction)
        .where(
            OracleFunction.application_id == app_id, OracleFunction.lifecycle_state != rows.DELETED
        )
    )
    if (
        int((await call.session.execute(live)).scalar_one())
        >= rows.settings().oracle_functions_max_per_app
    ):
        raise Refused(
            "LimitExceeded", "This application holds its limit of functions; delete one first.", 409
        )


async def get_function(call: Call, caller: Caller, function_id: str) -> Response:
    row = await rows.load_function(call, caller, function_id)
    return rows.reply(call, shape.function_json(row, _endpoint(call)))


async def list_functions(call: Call, caller: Caller) -> Response:
    query = rows.query_of(call)
    app_id = query.get("applicationId")
    if not app_id:
        raise shape.invalid("applicationId is required.")
    await rows.load_app(call, caller, app_id)
    found = await call.session.scalars(
        select(OracleFunction).where(OracleFunction.application_id == app_id)
    )
    items = [row for row in found if _listed(row, caller, query)]
    page, token = rows.paged(call, query, "list_functions", rows.sorted_rows(items, query))
    body = [shape.function_json(row, _endpoint(call)) for row in page]
    return rows.reply(call, body, headers=rows.next_headers(token))


def _listed(row: OracleFunction, caller: Caller, query: dict[str, str]) -> bool:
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


async def update_function(call: Call, caller: Caller, function_id: str) -> Response:
    row = await rows.load_function(call, caller, function_id, lock=True)
    body = shape.body_object(call.request.body)
    shape.unknown_fields(body, UPDATE_FUNCTION, "a function update")
    fields = shape.function_fields(body, row.body)
    if "sourceDetails" in body:
        # A new image can only run where containers run.
        invoke.require_containers()
    row.body = row.body | fields
    row.time_updated = call.now
    work = rows.record_work(call, "UPDATE_FUNCTION", row.body["compartmentId"], row.id)
    return rows.reply(
        call, shape.function_json(row, _endpoint(call)), headers={"opc-work-request-id": work}
    )


async def delete_function(call: Call, caller: Caller, function_id: str) -> Response:
    row = await rows.load_function(call, caller, function_id, lock=True)
    row.lifecycle_state = rows.DELETED
    row.time_updated = call.now
    work = rows.record_work(call, "DELETE_FUNCTION", row.body["compartmentId"], row.id)
    return rows.empty(call, 202, {"opc-work-request-id": work})
