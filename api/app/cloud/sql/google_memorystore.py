"""Memorystore instances (Valkey): create, read, list, change and delete.

Each change answers with an operation that is already done. The operation is kept, so its name can
be read back (GET, list, delete) as Google's clients expect. Locations and the list of operations
share their paths with Secret Manager: shared_handlers answer them only for a key with a SQL prefix,
and give None for any other call, so the secrets code answers it. An instance is RUNNING once its
server answers; the next read checks it.
"""

from datetime import UTC, datetime
from typing import Any

from sqlalchemy import select

from app.cloud import auth, secret_store
from app.cloud.call import Call, Refused
from app.cloud.sql import box
from app.cloud.sql import google_engine as engine
from app.cloud.sql import google_mem_values as mem
from app.cloud.sql import google_path as paths
from app.cloud.sql.google_path import Route
from app.cloud.sql.google_sql_common import require
from app.cloud.sql.settings_google import load
from app.cloud.sql.tables_google import SqlInstance, SqlOperation

SERVICE = engine.MEMORYSTORE
CREATE_QUERY = frozenset({"instanceId", "requestId"})
UPDATE_QUERY = frozenset({"updateMask", "requestId"})
DELETE_QUERY = frozenset({"requestId"})
LIST_QUERY = frozenset({"pageSize", "pageToken"})
NO_LIST_QUERY = frozenset()
NOT_FOUND = Refused("NOT_FOUND", "The instance does not exist.", 404)


def _location_check(location: str) -> None:
    """A location this server answers for. Another one is not found, as Google says for a bad
    one."""
    if location not in load().locations:
        raise Refused("NOT_FOUND", f"Location {location} is not found.", 404)


def _location_json(project: str, location: str) -> dict[str, Any]:
    return {
        "name": f"projects/{project}/locations/{location}",
        "locationId": location,
        "displayName": location,
        "labels": {},
    }


def _op_id(name: str) -> str:
    """The id inside an operation name. `matches` lets through only names of this server's shape,
    `operation-` and 32 hex digits, so nothing else reaches here."""
    return name.removeprefix("operation-")


async def _op_for(
    call: Call, project: str, location: str, name: str, prefix: str | None
) -> SqlOperation:
    """An operation of one of the caller's instances, in this project and region. A key with no
    SQL prefix sees none."""
    if prefix is None:
        raise Refused("NOT_FOUND", "The operation does not exist.", 404)
    op = await call.session.scalar(
        select(SqlOperation).where(
            SqlOperation.service == SERVICE,
            SqlOperation.project == project,
            SqlOperation.region == location,
            SqlOperation.id == _op_id(name),
        )
    )
    if op is None or not op.target.startswith(
        f"projects/{project}/locations/{location}/instances/{prefix}"
    ):
        raise Refused("NOT_FOUND", "The operation does not exist.", 404)
    return op


async def _record(call: Call, project: str, location: str, verb: str, name: str) -> SqlOperation:
    """Keeps the done operation of a change, under its own id."""
    target = f"projects/{project}/locations/{location}/instances/{name}"
    return engine.record(call.session, SERVICE, project, location, verb, target, "DONE")


async def _fetch(call: Call, project: str, location: str, name: str) -> SqlInstance:
    # Locked until the call ends, so two changes of one instance run one after the other.
    row = await call.session.scalar(
        select(SqlInstance)
        .where(
            SqlInstance.service == SERVICE,
            SqlInstance.project == project,
            SqlInstance.region == location,
            SqlInstance.name == name,
        )
        .with_for_update()
    )
    if row is None:
        raise NOT_FOUND
    return row


async def create(call: Call, caller: auth.Caller, route: Route) -> dict[str, Any]:
    engine.containers()
    project, location = route.values
    paths.check_query(route.query, CREATE_QUERY)
    name = mem.instance_id(route.query.get("instanceId"))
    require(caller, name)
    _location_check(location)
    mem.check_fields(route.body, mem.BODY_FIELDS)
    expected = f"projects/{project}/locations/{location}/instances/{name}"
    if route.body.get("name", expected) != expected:
        raise Refused("INVALID_ARGUMENT", "The name in the body does not match the ID.", 400)
    version = mem.engine_of(route.body.get("engineVersion"))
    settings = mem.settings_of(route.body)
    # The lock is taken before the name check, so a parallel create of the same name waits and sees
    # it.
    await box.capacity_lock(call.session, "google")
    exists = await call.session.scalar(
        select(SqlInstance.id).where(
            SqlInstance.service == SERVICE,
            SqlInstance.project == project,
            SqlInstance.region == location,
            SqlInstance.name == name,
        )
    )
    if exists is not None:
        raise Refused("ALREADY_EXISTS", "The instance already exists.", 409)
    if await engine.count_instances(call.session, project) >= load().google_sql_max_instances:
        raise Refused("RESOURCE_EXHAUSTED", "This server holds its limit of instances.", 429)
    now = datetime.now(UTC)
    row = SqlInstance(
        id=secret_store.digest("memorystore", project, location, name, now.isoformat())[:32],
        service=SERVICE,
        project=project,
        region=location,
        name=name,
        engine="VALKEY",
        version=version,
        phase="creating",
        settings=settings,
        secret=None,
        created_at=now,
        updated_at=now,
    )
    call.session.add(row)
    await call.session.flush()
    await engine.launch(call.session, call.settings, row, "creating")
    op = await _record(call, project, location, "create", name)
    return mem.operation_json(row, "create", mem.instance_json(row), op.id)


async def get_instance(call: Call, caller: auth.Caller, route: Route) -> dict[str, Any]:
    project, location, name = route.values
    require(caller, name)
    row = await _fetch(call, project, location, name)
    await engine.settle(call.session, call.settings, row)
    return mem.instance_json(row)


async def list_instances(call: Call, caller: auth.Caller, route: Route) -> dict[str, Any]:
    project, location = route.values
    paths.check_query(route.query, LIST_QUERY)
    digest = secret_store.digest("memorystore", "instances", project, location)
    size, after = paths.page_window(call, route.query, "pageSize", digest)
    prefix = caller.sql_prefix
    if prefix is None:
        return {"instances": [], "unreachable": []}
    statement = (
        select(SqlInstance)
        .where(SqlInstance.service == SERVICE, SqlInstance.project == project)
        .where(SqlInstance.region == location, SqlInstance.name.startswith(prefix))
        .order_by(SqlInstance.name)
        .limit(size + 1)
    )
    if after is not None:
        statement = statement.where(SqlInstance.name > after)
    found = list((await call.session.scalars(statement)).all())
    out: dict[str, Any] = {"instances": [], "unreachable": []}
    for row in found[:size]:
        await engine.settle(call.session, call.settings, row)
        out["instances"].append(mem.instance_json(row))
    if len(found) > size:
        out["nextPageToken"] = paths.next_page(call, digest, found[size - 1].name)
    return out


async def update(call: Call, caller: auth.Caller, route: Route) -> dict[str, Any]:
    """Changes the fields named in updateMask. A new node type or new configs restart the server."""
    project, location, name = route.values
    require(caller, name)
    paths.check_query(route.query, UPDATE_QUERY)
    row = await _fetch(call, project, location, name)
    await engine.settle(call.session, call.settings, row)
    body = dict(route.body)
    mask = route.query.get("updateMask", "")
    fields = [field.strip() for field in mask.split(",") if field.strip()] or list(body)
    for field in fields:
        if field not in mem.UPDATABLE:
            raise Refused("INVALID_ARGUMENT", f"The field {field!r} cannot change here.", 400)
    if set(body) - set(fields):
        raise Refused("INVALID_ARGUMENT", "The body has fields the update mask does not name.", 400)
    mem.check_fields(body, mem.BODY_FIELDS)
    new = mem.settings_of({key: body[key] for key in body if key in fields}, row.settings)
    restarts = (new["nodeType"], new["engineConfigs"]) != (
        row.settings["nodeType"],
        row.settings["engineConfigs"],
    )
    row.settings = new
    row.updated_at = call.now
    if restarts and row.container_id is not None:
        await engine.recreate(engine.containers(), call.settings, row)
    op = await _record(call, project, location, "update", name)
    return mem.operation_json(row, "update", mem.instance_json(row), op.id)


async def delete(call: Call, caller: auth.Caller, route: Route) -> dict[str, Any]:
    project, location, name = route.values
    require(caller, name)
    paths.check_query(route.query, DELETE_QUERY)
    row = await _fetch(call, project, location, name)
    if row.settings.get("deletionProtectionEnabled"):
        raise Refused(
            "FAILED_PRECONDITION", "Deletion protection is enabled for this instance.", 400
        )
    await engine.remove_all(engine.containers(), row)
    await call.session.delete(row)
    op = await _record(call, project, location, "delete", name)
    return mem.operation_json(row, "delete", None, op.id)


async def list_locations(call: Call, caller: auth.Caller, route: Route) -> dict[str, Any]:
    (project,) = route.values
    paths.check_query(route.query, NO_LIST_QUERY)
    return {"locations": [_location_json(project, loc) for loc in load().locations]}


async def get_location(call: Call, caller: auth.Caller, route: Route) -> dict[str, Any]:
    project, location = route.values
    if location not in load().locations:
        raise Refused("NOT_FOUND", f"Location {location} is not found.", 404)
    return _location_json(project, location)


async def list_operations(call: Call, caller: auth.Caller, route: Route) -> dict[str, Any]:
    project, location = route.values
    paths.check_query(route.query, LIST_QUERY)
    digest = secret_store.digest("memorystore", "operations", project, location)
    size, after = paths.page_window(call, route.query, "pageSize", digest)
    prefix = caller.sql_prefix
    if prefix is None:
        return {"operations": []}
    statement = (
        select(SqlOperation)
        .where(SqlOperation.service == SERVICE, SqlOperation.project == project)
        .where(SqlOperation.region == location)
        .where(
            SqlOperation.target.startswith(
                f"projects/{project}/locations/{location}/instances/{prefix}"
            )
        )
        .order_by(SqlOperation.id)
        .limit(size + 1)
    )
    if after is not None:
        statement = statement.where(SqlOperation.id > after)
    found = list((await call.session.scalars(statement)).all())
    out: dict[str, Any] = {"operations": [mem.operation_view(op) for op in found[:size]]}
    if len(found) > size:
        out["nextPageToken"] = paths.next_page(call, digest, found[size - 1].id)
    return out


async def get_operation(call: Call, caller: auth.Caller, route: Route) -> dict[str, Any]:
    project, location, name = route.values
    op = await _op_for(call, project, location, name, caller.sql_prefix)
    return mem.operation_view(op)


async def delete_operation(call: Call, caller: auth.Caller, route: Route) -> dict[str, Any]:
    project, location, name = route.values
    op = await _op_for(call, project, location, name, caller.sql_prefix)
    await call.session.delete(op)
    return {}


async def cancel_operation(call: Call, caller: auth.Caller, route: Route) -> dict[str, Any]:
    """Every operation here is done when it is kept, so there is nothing to cancel."""
    project, location, name = route.values
    await _op_for(call, project, location, name, caller.sql_prefix)
    raise Refused("FAILED_PRECONDITION", "The operation is already done.", 400)


HANDLERS: dict[str, Any] = {
    "POST projects/*/locations/*/instances": create,
    "GET projects/*/locations/*/instances": list_instances,
    "GET projects/*/locations/*/instances/*": get_instance,
    "PATCH projects/*/locations/*/instances/*": update,
    "DELETE projects/*/locations/*/instances/*": delete,
    "GET projects/*/locations": list_locations,
    "GET projects/*/locations/*": get_location,
    "GET projects/*/locations/*/operations": list_operations,
    "GET projects/*/locations/*/operations/*": get_operation,
    "DELETE projects/*/locations/*/operations/*": delete_operation,
    "POST projects/*/locations/*/operations/*:cancel": cancel_operation,
}
