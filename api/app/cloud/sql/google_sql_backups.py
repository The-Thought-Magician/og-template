"""Cloud SQL backup runs and the restore of one.

A backup is a logical dump (`pg_dumpall`) into the backups folder of the instance. It is not a
physical snapshot, so the docs say it can be slower and larger. Taking, reading, and removing a
backup need the instance running, because the dump runs in its container.
"""

from contextlib import suppress
from typing import Any

from sqlalchemy import select

from app.cloud import auth, secret_store
from app.cloud.call import Call, Refused
from app.cloud.sql import google_engine as engine
from app.cloud.sql import google_path as paths
from app.cloud.sql import google_tiers as tiers
from app.cloud.sql import google_values as values
from app.cloud.sql.google_path import Route
from app.cloud.sql.google_sql_common import SERVICE, dict_of, fetch, require
from app.cloud.sql.tables_google import SqlBackup, SqlInstance

BACKUP_FIELDS = frozenset({"description", "kind", "instance", "project", "backupKind"})
RESTORE_FIELDS = frozenset({"restoreBackupContext", "kind"})
CONTEXT_FIELDS = frozenset({"backupRunId", "instanceId", "project", "kind"})
LIST_QUERY = frozenset({"maxResults", "pageToken"})
MAX_DESCRIPTION = 1024


async def _settled(call: Call, caller: auth.Caller, route: Route) -> SqlInstance:
    project, name = route.values[0], route.values[1]
    require(caller, name)
    row = await fetch(call.session, project, name)
    await engine.settle(call.session, call.settings, row)
    return row


async def _running(call: Call, caller: auth.Caller, route: Route) -> SqlInstance:
    row = await _settled(call, caller, route)
    if row.phase != "running" or row.container_id is None:
        raise Refused("FAILED_PRECONDITION", "The instance must be running for a backup.", 400)
    return row


def _run_id(value: str) -> int:
    try:
        return int(value)
    except ValueError:
        raise Refused("NOT_FOUND", "The backup run does not exist.", 404) from None


async def _run(call: Call, row: SqlInstance, run_id: int) -> SqlBackup:
    run = await call.session.scalar(
        select(SqlBackup).where(SqlBackup.instance_id == row.id, SqlBackup.id == run_id)
    )
    if run is None:
        raise Refused("NOT_FOUND", "The backup run does not exist.", 404)
    return run


def _description(body: dict[str, Any]) -> str:
    text = body.get("description", "")
    if not isinstance(text, str) or len(text) > MAX_DESCRIPTION:
        raise Refused("INVALID_ARGUMENT", "The description is not valid.", 400)
    return text


async def insert_backup(call: Call, caller: auth.Caller, route: Route) -> dict[str, Any]:
    row = await _running(call, caller, route)
    paths.only_keys(route.body, BACKUP_FIELDS, "field")
    run = SqlBackup(
        instance_id=row.id,
        status="running",
        kind="ON_DEMAND",
        description=_description(route.body),
        secret=row.secret,
        started_at=call.now,
        created_at=call.now,
    )
    call.session.add(run)
    await call.session.flush()
    folder_file = f"{tiers.BACKUP_FOLDER}/{run.id}.sql"
    argv = ["pg_dumpall", "-U", "postgres", "--clean", "--if-exists", "-f", folder_file]
    result = await engine.containers().execute(row.container_id or "", argv)
    run.ended_at = call.now
    run.status = "successful" if result.exit_code == 0 else "failed"
    op = engine.record(call.session, SERVICE, row.project, row.region, "BACKUP", row.name, "DONE")
    if result.exit_code != 0:
        # A half-written dump is removed, so no file is left that no run points to.
        with suppress(Refused):
            await engine.containers().execute(row.container_id or "", ["rm", "-f", folder_file])
        op.error = "The backup did not finish."
    return values.operation_json(op)


async def list_backups(call: Call, caller: auth.Caller, route: Route) -> dict[str, Any]:
    row = await _settled(call, caller, route)
    paths.check_query(route.query, LIST_QUERY)
    digest = secret_store.digest("sql", "backups", row.id)
    size, after = paths.page_window(call, route.query, "maxResults", digest)
    statement = select(SqlBackup).where(SqlBackup.instance_id == row.id).order_by(SqlBackup.id)
    statement = statement.limit(size + 1)
    if after is not None:
        statement = statement.where(SqlBackup.id > _run_id(after))
    found = list((await call.session.scalars(statement)).all())
    out: dict[str, Any] = {
        "kind": "sql#backupRunsList",
        "items": [values.backup_json(row, run) for run in found[:size]],
    }
    if len(found) > size:
        out["nextPageToken"] = paths.next_page(call, digest, str(found[size - 1].id))
    return out


async def get_backup(call: Call, caller: auth.Caller, route: Route) -> dict[str, Any]:
    row = await _settled(call, caller, route)
    return values.backup_json(row, await _run(call, row, _run_id(route.values[2])))


async def delete_backup(call: Call, caller: auth.Caller, route: Route) -> dict[str, Any]:
    row = await _running(call, caller, route)
    run = await _run(call, row, _run_id(route.values[2]))
    file = f"{tiers.BACKUP_FOLDER}/{run.id}.sql"
    result = await engine.containers().execute(row.container_id or "", ["rm", "-f", file])
    if result.exit_code != 0:
        raise Refused("INTERNAL", "The backup file could not be removed. Try again.", 500)
    await call.session.delete(run)
    op = engine.record(
        call.session, SERVICE, row.project, row.region, "DELETE_BACKUP", row.name, "DONE"
    )
    return values.operation_json(op)


async def restore_backup(call: Call, caller: auth.Caller, route: Route) -> dict[str, Any]:
    """The instance's data is replaced by the dump. Only the same instance's backups are taken."""
    row = await _settled(call, caller, route)
    if row.phase in engine.STARTING:
        raise Refused("FAILED_PRECONDITION", "The instance is still starting.", 400)
    paths.only_keys(route.body, RESTORE_FIELDS, "field")
    context = dict_of(route.body.get("restoreBackupContext"), "restoreBackupContext")
    paths.only_keys(context, CONTEXT_FIELDS, "field")
    same_name = context.get("instanceId", row.name) == row.name
    same_project = context.get("project", row.project) == row.project
    if not (same_name and same_project):
        raise values.refuse_unbuilt("Restoring a backup of another instance")
    run = await _run(call, row, _run_id(str(context.get("backupRunId", ""))))
    if run.status != "successful":
        raise Refused("FAILED_PRECONDITION", "Only a successful backup can be restored.", 400)
    started = await engine.restore(engine.containers(), call.settings, row, run)
    op = engine.record(
        call.session, SERVICE, row.project, row.region, "RESTORE_VOLUME", row.name, "RUNNING"
    )
    if not started:
        op.status = "DONE"
        op.ended_at = call.now
        op.error = (
            "The server did not start after the restore. The instance is failed; restore again."
        )
    return values.operation_json(op)


HANDLERS: dict[str, Any] = {
    "POST projects/*/instances/*/backupRuns": insert_backup,
    "GET projects/*/instances/*/backupRuns": list_backups,
    "GET projects/*/instances/*/backupRuns/*": get_backup,
    "DELETE projects/*/instances/*/backupRuns/*": delete_backup,
    "POST projects/*/instances/*/restoreBackup": restore_backup,
}
