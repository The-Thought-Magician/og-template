"""Cloud SQL instances, their operations, tiers and flags.

Each change answers with an operation. A new or restarted instance is RUNNING until its server
answers; the next read of the instance or the operation checks it once.
"""

import secrets
import uuid
from typing import Any

from sqlalchemy import select

from app.cloud import auth, secret_store
from app.cloud.call import Call, Refused
from app.cloud.sql import box
from app.cloud.sql import google_engine as engine
from app.cloud.sql import google_path as paths
from app.cloud.sql import google_tiers as tiers
from app.cloud.sql import google_values as values
from app.cloud.sql.google_path import Route
from app.cloud.sql.google_sql_common import (
    SERVICE,
    dict_of,
    exists,
    fetch,
    may_use,
    refresh_operation,
    require,
)
from app.cloud.sql.settings_google import load
from app.cloud.sql.tables_google import SqlDatabase, SqlInstance, SqlOperation, SqlUser

INSERT_FIELDS = frozenset({"name", "region", "databaseVersion", "settings", "rootPassword", "kind"})
PATCH_FIELDS = frozenset({"name", "region", "databaseVersion", "settings", "kind"})
LIST_QUERY = frozenset({"maxResults", "pageToken"})
OPERATIONS_QUERY = frozenset({"maxResults", "pageToken", "instance"})
ROOT_PASSWORD = "rootPassword"


def _runtime(settings: dict[str, Any]) -> tuple[object, ...]:
    """The settings a container is made from. Changing them means a new container."""
    return (settings["tier"], settings.get("databaseFlags", []), settings["dataDiskSizeGb"])


async def _apply(call: Call, row: SqlInstance, new: dict[str, Any]) -> None:
    """Stores the new settings. A bigger tier or flags restart the container; a disk only grows."""
    if new["dataDiskSizeGb"] < row.settings["dataDiskSizeGb"]:
        raise Refused("INVALID_ARGUMENT", "The data disk can only grow.", 400)
    changed = _runtime(new) != _runtime(row.settings)
    row.settings = new
    row.updated_at = call.now
    if changed and row.container_id is not None:
        await engine.recreate(engine.containers(), call.settings, row)


async def _follow_policy(call: Call, row: SqlInstance, sent: dict[str, Any]) -> None:
    """The official way to stop and start an instance: a change that sends its activation policy.
    Only a sent policy acts, so a stored one does not stop an instance that a start has made run."""
    policy = sent.get("activationPolicy")
    if policy == "NEVER" and row.phase in engine.RUNNING:
        await engine.stop(engine.containers(), row)
    elif policy == "ALWAYS" and row.phase == "stopped":
        await engine.start(engine.containers(), call.settings, row)


def _check_identity(body: dict[str, Any], row: SqlInstance) -> None:
    """Name, region and version are set at insert. A body may repeat them, but not change them."""
    current = {"name": row.name, "region": row.region, "databaseVersion": row.version}
    for key, value in current.items():
        if key in body and body[key] != value:
            raise Refused("INVALID_ARGUMENT", f"{key} cannot change after the insert.", 400)


async def insert(call: Call, caller: auth.Caller, route: Route) -> dict[str, Any]:
    engine.containers()
    project = route.values[0]
    body = route.body
    paths.only_keys(body, INSERT_FIELDS, "field")
    name = values.instance_name(body.get("name"))
    require(caller, name)
    region = values.region_of(body.get("region"))
    version = values.database_version(body.get("databaseVersion"))
    settings = values.parse_settings(
        dict_of(body.get("settings"), "settings"),
        values.DEFAULT_SETTINGS,
        load().google_sql_max_disk_gb,
    )
    root = body.get(ROOT_PASSWORD) or secrets.token_urlsafe(24)
    values.password_of(root)
    # Locked before the name check, as the count is, so parallel creates of one name cannot both
    # pass.
    await box.capacity_lock(call.session, "google")
    if await exists(call.session, project, name):
        raise Refused("ALREADY_EXISTS", "The instance already exists.", 409)
    if await engine.count_instances(call.session, project) >= load().google_sql_max_instances:
        raise Refused("RESOURCE_EXHAUSTED", "This server holds its limit of instances.", 429)
    row = SqlInstance(
        id=uuid.uuid4().hex,
        service=SERVICE,
        project=project,
        region=region,
        name=name,
        engine="POSTGRES",
        version=version,
        phase="creating",
        settings=settings,
        secret=engine.seal_root(call.settings, root),
        created_at=call.now,
        updated_at=call.now,
    )
    call.session.add(row)
    await call.session.flush()
    await engine.launch(call.session, call.settings, row, "creating")
    await _follow_policy(call, row, settings)
    call.session.add_all(
        [
            SqlDatabase(instance_id=row.id, name="postgres", charset="UTF8", collation=""),
            SqlUser(instance_id=row.id, name="postgres"),
        ]
    )
    op = engine.record(call.session, SERVICE, project, region, "CREATE", name, "RUNNING")
    return values.operation_json(op)


async def get_instance(call: Call, caller: auth.Caller, route: Route) -> dict[str, Any]:
    project, name = route.values
    require(caller, name)
    row = await fetch(call.session, project, name)
    await engine.settle(call.session, call.settings, row)
    return values.instance_json(row)


async def list_instances(call: Call, caller: auth.Caller, route: Route) -> dict[str, Any]:
    project = route.values[0]
    paths.check_query(route.query, LIST_QUERY)
    digest = secret_store.digest("sql", "instances", project)
    size, after = paths.page_window(call, route.query, "maxResults", digest)
    prefix = caller.sql_prefix
    if prefix is None:
        return {"kind": "sql#instancesList", "items": []}
    statement = (
        select(SqlInstance)
        .where(SqlInstance.service == SERVICE, SqlInstance.project == project)
        .where(SqlInstance.name.startswith(prefix))
        .order_by(SqlInstance.name)
        .limit(size + 1)
    )
    if after is not None:
        statement = statement.where(SqlInstance.name > after)
    rows = list((await call.session.scalars(statement)).all())
    out: dict[str, Any] = {"kind": "sql#instancesList", "items": []}
    for row in rows[:size]:
        await engine.settle(call.session, call.settings, row)
        out["items"].append(values.instance_json(row))
    if len(rows) > size:
        out["nextPageToken"] = paths.next_page(call, digest, rows[size - 1].name)
    return out


async def patch_instance(call: Call, caller: auth.Caller, route: Route) -> dict[str, Any]:
    project, name = route.values
    require(caller, name)
    row = await fetch(call.session, project, name)
    paths.only_keys(route.body, PATCH_FIELDS, "field")
    _check_identity(route.body, row)
    await engine.settle(call.session, call.settings, row)
    new = row.settings
    sent: dict[str, Any] = {}
    if "settings" in route.body:
        sent = dict_of(route.body["settings"], "settings")
        new = values.parse_settings(sent, row.settings, load().google_sql_max_disk_gb)
    await _apply(call, row, new)
    await _follow_policy(call, row, sent)
    op = engine.record(call.session, SERVICE, project, row.region, "UPDATE", name, "DONE")
    return values.operation_json(op)


async def update_instance(call: Call, caller: auth.Caller, route: Route) -> dict[str, Any]:
    """A full replace: settings that are not sent go back to the defaults."""
    project, name = route.values
    require(caller, name)
    row = await fetch(call.session, project, name)
    paths.only_keys(route.body, PATCH_FIELDS, "field")
    _check_identity(route.body, row)
    await engine.settle(call.session, call.settings, row)
    sent = dict_of(route.body.get("settings"), "settings")
    new = values.parse_settings(sent, values.DEFAULT_SETTINGS, load().google_sql_max_disk_gb)
    await _apply(call, row, new)
    await _follow_policy(call, row, sent)
    op = engine.record(call.session, SERVICE, project, row.region, "UPDATE", name, "DONE")
    return values.operation_json(op)


async def delete_instance(call: Call, caller: auth.Caller, route: Route) -> dict[str, Any]:
    project, name = route.values
    require(caller, name)
    row = await fetch(call.session, project, name)
    if row.settings.get("deletionProtectionEnabled"):
        raise Refused(
            "FAILED_PRECONDITION", "Deletion protection is enabled for this instance.", 400
        )
    await engine.remove_all(engine.containers(), row)
    await call.session.delete(row)
    op = engine.record(call.session, SERVICE, project, row.region, "DELETE", name, "DONE")
    return values.operation_json(op)


async def _running_row(call: Call, caller: auth.Caller, route: Route) -> SqlInstance:
    project, name = route.values
    require(caller, name)
    row = await fetch(call.session, project, name)
    await engine.settle(call.session, call.settings, row)
    return row


async def start_instance(call: Call, caller: auth.Caller, route: Route) -> dict[str, Any]:
    row = await _running_row(call, caller, route)
    if row.phase != "stopped":
        raise Refused("FAILED_PRECONDITION", "The instance is not stopped.", 400)
    await engine.start(engine.containers(), call.settings, row)
    op = engine.record(
        call.session, SERVICE, row.project, row.region, "UPDATE", row.name, "RUNNING"
    )
    return values.operation_json(op)


async def stop_instance(call: Call, caller: auth.Caller, route: Route) -> dict[str, Any]:
    row = await _running_row(call, caller, route)
    if row.phase not in engine.RUNNING:
        raise Refused("FAILED_PRECONDITION", "The instance is not running.", 400)
    await engine.stop(engine.containers(), row)
    op = engine.record(call.session, SERVICE, row.project, row.region, "UPDATE", row.name, "DONE")
    return values.operation_json(op)


async def restart_instance(call: Call, caller: auth.Caller, route: Route) -> dict[str, Any]:
    row = await _running_row(call, caller, route)
    if row.phase not in engine.RUNNING:
        raise Refused("FAILED_PRECONDITION", "The instance is not running.", 400)
    drv = engine.containers()
    await engine.stop(drv, row)
    await engine.start(drv, call.settings, row)
    op = engine.record(
        call.session, SERVICE, row.project, row.region, "RESTART", row.name, "RUNNING"
    )
    return values.operation_json(op)


async def connect_settings(call: Call, caller: auth.Caller, route: Route) -> dict[str, Any]:
    row = await _running_row(call, caller, route)
    return values.connect_json(row)


async def list_tiers(call: Call, caller: auth.Caller, route: Route) -> dict[str, Any]:
    paths.check_query(route.query, frozenset())
    items = [values.tier_json(name) for name in sorted(tiers.TIERS)]
    return {"kind": "sql#tiersList", "items": items}


async def list_flags(call: Call, caller: auth.Caller, route: Route) -> dict[str, Any]:
    paths.check_query(route.query, frozenset({"databaseVersion"}))
    version = route.query.get("databaseVersion")
    if version is not None and version not in tiers.POSTGRES_IMAGES:
        raise values.refuse_unbuilt(f"The version {version}")
    items = [values.flag_json(name) for name in sorted(tiers.FLAGS)]
    return {"kind": "sql#flagsList", "items": items}


async def _op_for(call: Call, caller: auth.Caller, route: Route) -> SqlOperation:
    project, op_id = route.values
    op = await call.session.scalar(
        select(SqlOperation).where(
            SqlOperation.service == SERVICE,
            SqlOperation.project == project,
            SqlOperation.id == op_id,
        )
    )
    if op is None or not may_use(caller, op.target):
        raise Refused("NOT_FOUND", "The operation does not exist.", 404)
    return op


async def get_operation(call: Call, caller: auth.Caller, route: Route) -> dict[str, Any]:
    op = await _op_for(call, caller, route)
    await refresh_operation(call.session, call.settings, op)
    return values.operation_json(op)


async def cancel_operation(call: Call, caller: auth.Caller, route: Route) -> dict[str, Any]:
    op = await _op_for(call, caller, route)
    await refresh_operation(call.session, call.settings, op)
    if op.status == "DONE":
        raise Refused("FAILED_PRECONDITION", "The operation is already done.", 400)
    raise Refused("FAILED_PRECONDITION", "A running operation cannot be cancelled here.", 400)


async def list_operations(call: Call, caller: auth.Caller, route: Route) -> dict[str, Any]:
    project = route.values[0]
    paths.check_query(route.query, OPERATIONS_QUERY)
    digest = secret_store.digest("sql", "operations", project)
    size, after = paths.page_window(call, route.query, "maxResults", digest)
    prefix = caller.sql_prefix
    if prefix is None:
        return {"kind": "sql#operationsList", "items": []}
    statement = (
        select(SqlOperation)
        .where(SqlOperation.service == SERVICE, SqlOperation.project == project)
        .where(SqlOperation.target.startswith(prefix))
        .order_by(SqlOperation.id)
        .limit(size + 1)
    )
    if "instance" in route.query:
        statement = statement.where(SqlOperation.target == route.query["instance"])
    if after is not None:
        statement = statement.where(SqlOperation.id > after)
    rows = list((await call.session.scalars(statement)).all())
    out: dict[str, Any] = {"kind": "sql#operationsList", "items": []}
    for op in rows[:size]:
        await refresh_operation(call.session, call.settings, op)
        out["items"].append(values.operation_json(op))
    if len(rows) > size:
        out["nextPageToken"] = paths.next_page(call, digest, rows[size - 1].id)
    return out


HANDLERS: dict[str, Any] = {
    "POST projects/*/instances": insert,
    "GET projects/*/instances": list_instances,
    "GET projects/*/instances/*": get_instance,
    "PATCH projects/*/instances/*": patch_instance,
    "PUT projects/*/instances/*": update_instance,
    "DELETE projects/*/instances/*": delete_instance,
    "POST projects/*/instances/*:start": start_instance,
    "POST projects/*/instances/*:stop": stop_instance,
    "POST projects/*/instances/*/restart": restart_instance,
    "GET projects/*/instances/*/connectSettings": connect_settings,
    "GET projects/*/tiers": list_tiers,
    "GET flags": list_flags,
    "GET projects/*/operations": list_operations,
    "GET projects/*/operations/*": get_operation,
    "POST projects/*/operations/*/cancel": cancel_operation,
}
