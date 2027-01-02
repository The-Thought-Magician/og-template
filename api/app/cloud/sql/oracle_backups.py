"""Backups and restores of an Autonomous Database, at the cloud's addresses.

A backup is a `pg_dump -Fc` file in the database's own backup volume, written by `pg_dump` in the
running container. A restore is `pg_restore --clean` in the running container, so it replaces the
data in place. The file is named from the backup's row number, so no client text is a file name or
a word of a shell line. A backup needs the database to be AVAILABLE. Deleting a backup removes its
file in a short container, so it works when the database is stopped too. Terminating a database
marks its backups DELETED (the cloud may keep long-term ones; that is not built here).
"""

from datetime import datetime, timedelta
from typing import Any

from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncSession
from starlette.responses import Response

from app.cloud.auth import Caller
from app.cloud.call import Call, Refused
from app.cloud.sql import oracle_engine as engine
from app.cloud.sql import oracle_render as render
from app.cloud.sql import oracle_rows as rows
from app.cloud.sql import oracle_shape as shape
from app.cloud.sql import oracle_work as work
from app.cloud.sql.settings_oracle import sql_settings
from app.cloud.sql.tables_oracle import OracleSqlBackup, OracleSqlInstance

KIND = "autonomous"
BACKUP = "backup"
DUMP_TIMEOUT_S = 600
# Our limits for a long-term backup's retention, in days. The cloud's own limits are Not confirmed.
RETENTION_MIN = 1
RETENTION_MAX = 3650
STATES = ("CREATING", "ACTIVE", "DELETING", "DELETED", "FAILED", "UPDATING")
TYPES = ("FULL", "LONGTERM")
CREATE_REFUSED: dict[str, str] = {
    "backupDestinationDetails": (
        "Backups stay on this server's own disk; object storage is not built here."
    ),
}
RESTORE_REFUSED: dict[str, str] = {
    "databaseSCN": "A restore to an Oracle SCN is not built here, because PostgreSQL has no SCN.",
}
NOT_ACTIVE = "The backup is not active."
NOT_AVAILABLE = "The database must be AVAILABLE for this."


def view(row: OracleSqlBackup) -> dict[str, Any]:
    """The backup as the cloud shows it. The size is in bytes here, and in TB as the cloud names
    it."""
    tb = (row.size_bytes or 0) / 1024**4
    expiry = _expiry(row)
    return {
        "id": shape.ocid(BACKUP, row.id),
        "compartmentId": row.scope,
        "autonomousDatabaseId": shape.ocid(KIND, row.database_id),
        "displayName": row.name,
        "type": row.kind,
        "isAutomatic": False,
        "timeStarted": shape.timestamp(row.time_started),
        "timeEnded": shape.timestamp(row.time_ended),
        "lifecycleState": row.state,
        "lifecycleDetails": None,
        "databaseSizeInTBs": tb,
        "sizeInTBs": tb,
        "isRestorable": row.state == "ACTIVE",
        "retentionPeriodInDays": row.retention_days,
        "timeAvailableTill": shape.timestamp(expiry),
        "dbVersion": "PostgreSQL",
        "infrastructureType": "CLOUD",
        "backupDestinationDetails": None,
    }


def _expiry(row: OracleSqlBackup) -> datetime | None:
    if row.time_ended is None or not row.retention_days:
        return None
    return row.time_ended + timedelta(days=row.retention_days)


def _when(body: dict[str, Any]) -> datetime | None:
    """The restore time. It needs a time zone, so no guess is made about the server's clock."""
    value = shape.text(body, "timestamp")
    if value is None:
        return None
    try:
        when = datetime.fromisoformat(value)
    except ValueError:
        raise shape.invalid("timestamp is not a time.") from None
    if when.tzinfo is None:
        raise shape.invalid("timestamp needs a time zone.")
    return when


async def _used_bytes(session: AsyncSession, database_id: int) -> int:
    """The bytes of the finished backup files of one database. A file being written is not
    counted."""
    total = await session.scalar(
        select(func.coalesce(func.sum(OracleSqlBackup.size_bytes), 0)).where(
            OracleSqlBackup.database_id == database_id, OracleSqlBackup.state == "ACTIVE"
        )
    )
    return int(total or 0)


async def _size(database: OracleSqlInstance, path: str) -> int:
    """The size of the file in bytes, or -1 when it cannot be read."""
    measured = await engine.run_in(database, ["stat", "-c", "%s", path])
    digits = measured.output.strip()
    return int(digits) if measured.exit_code == 0 and digits.isdigit() else -1


async def _remove_quietly(database: OracleSqlInstance, path: str) -> None:
    """Removes a file that a failed step left behind. A failure here must not hide the first one."""
    try:
        await engine.run_in(database, ["rm", "-f", path])
    except Refused:
        pass


async def _dump(session: AsyncSession, database: OracleSqlInstance, row: OracleSqlBackup) -> int:
    """Writes the dump into the backup volume and returns its size. A failed or too big dump is
    removed."""
    path = f"{engine.BACKUP_MOUNT}/{row.file}"
    done = await engine.run_in(
        database,
        ["pg_dump", "-U", "admin", "-d", row.db_name, "-Fc", "-f", path],
        DUMP_TIMEOUT_S,
    )
    if done.exit_code != 0:
        await _remove_quietly(database, path)
        raise Refused("IncorrectState", "The database could not be dumped. Try again.", 409)
    size = await _size(database, path)
    limit = sql_settings().oracle_sql_backup_max_mb * 1024 * 1024
    if size < 0 or await _used_bytes(session, database.id) + size > limit:
        await _remove_quietly(database, path)
        raise Refused(
            "LimitExceeded",
            "The backups of this database would pass the "
            f"{sql_settings().oracle_sql_backup_max_mb} MB this server keeps.",
            409,
        )
    return size


async def create_backup(call: Call, caller: Caller) -> Response:
    body = shape.body_of(call.request.body)
    shape.refuse_listed(body, CREATE_REFUSED)
    value = shape.text(body, "autonomousDatabaseId", required=True) or ""
    database = await rows.instance(call.session, caller, KIND, value, lock=True)
    if database.state != "AVAILABLE":
        raise Refused("IncorrectState", NOT_AVAILABLE, 409)
    long_term = shape.flag(body, "isLongTermBackup") or False
    days = shape.integer(
        body, "retentionPeriodInDays", RETENTION_MIN, RETENTION_MAX, required=long_term
    )
    if days is not None and not long_term:
        raise shape.invalid(
            "retentionPeriodInDays is for a long-term backup; send isLongTermBackup true."
        )
    stamp = call.now.strftime("%Y%m%d%H%M%S")
    name = shape.text(body, "displayName") or f"{database.name}-{stamp}"
    if not rows.may_use(caller, name):
        raise Refused("NotAuthorized", "This key may not use that name.", 403)
    row = OracleSqlBackup(
        scope=database.scope,
        name=name,
        database_id=database.id,
        db_name=str(database.settings["db_name"]),
        kind="LONGTERM" if long_term else "FULL",
        state="CREATING",
        retention_days=days,
        file=None,
        volume=engine.backup_volume_of(database),
        size_bytes=None,
        time_started=call.now,
        time_ended=None,
        created_at=call.now,
        updated_at=call.now,
    )
    call.session.add(row)
    # The id names the file, so the row is flushed first; no client text is ever a file name.
    await call.session.flush()
    row.file = f"backup-{row.id}.dump"
    row.size_bytes = await _dump(call.session, database, row)
    row.time_ended = call.now
    row.state = "ACTIVE"
    rows.touch(call, row)
    work_id = await work.record(
        call, database.scope, "CREATE_AUTONOMOUS_DATABASE_BACKUP", shape.ocid(BACKUP, row.id)
    )
    return render.reply(call, view(row), 202, work=work_id)


async def get_backup(call: Call, caller: Caller, value: str) -> Response:
    row = await rows.backup(call.session, caller, value)
    return render.reply(call, view(row))


async def list_backups(call: Call, caller: Caller) -> Response:
    query = shape.query_of(call.request.query)
    clauses: list[Any] = [
        rows.visible(OracleSqlBackup, caller),
        OracleSqlBackup.kind != rows.CACHE_BACKUP_KIND,
    ]
    if (database := shape.text(query, "autonomousDatabaseId")) is not None:
        clauses.append(OracleSqlBackup.database_id == shape.row_number(KIND, database))
    if (scope := shape.text(query, "compartmentId")) is not None:
        clauses.append(OracleSqlBackup.scope == scope)
    if (name := shape.text(query, "displayName")) is not None:
        clauses.append(OracleSqlBackup.name == name)
    if (state := shape.pick(query.get("lifecycleState"), STATES, "lifecycleState")) is not None:
        clauses.append(OracleSqlBackup.state == state)
    if (kind := shape.pick(query.get("type"), TYPES, "type")) is not None:
        clauses.append(OracleSqlBackup.kind == kind)
    found, token = await rows.page(call, OracleSqlBackup, clauses, query)
    return render.reply(call, [view(row) for row in found], next_page=token)


async def update_backup(call: Call, caller: Caller, value: str) -> Response:
    body = shape.body_of(call.request.body)
    for key in body:
        if key != "retentionPeriodInDays":
            raise shape.invalid(f"{key} cannot be changed on a backup.")
    days = shape.integer(body, "retentionPeriodInDays", RETENTION_MIN, RETENTION_MAX, required=True)
    row = await rows.backup(call.session, caller, value, lock=True)
    if row.state != "ACTIVE":
        raise Refused("IncorrectState", NOT_ACTIVE, 409)
    if row.kind != "LONGTERM":
        raise shape.invalid("Only a long-term backup has a retention period.")
    row.retention_days = days
    rows.touch(call, row)
    work_id = await work.record(
        call, row.scope, "UPDATE_AUTONOMOUS_DATABASE_BACKUP", shape.ocid(BACKUP, row.id)
    )
    return render.reply(call, view(row), work=work_id)


async def delete_backup(call: Call, caller: Caller, value: str) -> Response:
    row = await rows.backup(call.session, caller, value, lock=True)
    if row.state != "ACTIVE":
        raise Refused("IncorrectState", NOT_ACTIVE, 409)
    database = await call.session.get(OracleSqlInstance, row.database_id)
    if database is None or database.volume is None:
        raise Refused("IncorrectState", "The database of this backup is gone.", 409)
    row.state = "DELETING"
    await engine.tidy(database, ["rm", "-f", f"{engine.BACKUP_MOUNT}/{row.file}"])
    row.state = "DELETED"
    row.deleted_at = call.now
    row.file = None
    row.size_bytes = None
    rows.touch(call, row)
    work_id = await work.record(
        call, row.scope, "DELETE_AUTONOMOUS_DATABASE_BACKUP", shape.ocid(BACKUP, row.id)
    )
    return render.reply(call, None, 202, work=work_id)


async def _restorable(
    session: AsyncSession, database: OracleSqlInstance, when: datetime | None, now: datetime
) -> OracleSqlBackup:
    """The newest active backup that ended at or before `when` (or the newest one, with no time),
    and that its retention has not passed. No background loop expires backups, so this checks it."""
    stmt = (
        select(OracleSqlBackup)
        .where(OracleSqlBackup.database_id == database.id, OracleSqlBackup.state == "ACTIVE")
        .order_by(OracleSqlBackup.time_ended.desc(), OracleSqlBackup.id.desc())
    )
    for candidate in await session.scalars(stmt):
        ended = candidate.time_ended
        if ended is None or (when is not None and ended > when):
            continue
        expiry = _expiry(candidate)
        if expiry is not None and expiry < now:
            continue
        return candidate
    raise Refused(
        "InvalidParameter", "No usable backup of this database is at or before that time.", 400
    )


async def restore_database(call: Call, caller: Caller, value: str) -> Response:
    body = shape.body_of(call.request.body)
    shape.refuse_listed(body, RESTORE_REFUSED)
    latest = shape.flag(body, "latest") or False
    when = _when(body)
    if latest == (when is not None):
        raise shape.invalid("Send either latest true or a timestamp, and not both or neither.")
    database = await rows.instance(call.session, caller, KIND, value, lock=True)
    if database.state != "AVAILABLE":
        raise Refused("IncorrectState", NOT_AVAILABLE, 409)
    backup = await _restorable(call.session, database, when, call.now)
    done = await engine.run_in(
        database,
        [
            "pg_restore",
            "-U",
            "admin",
            "-d",
            str(database.settings["db_name"]),
            "--clean",
            "--if-exists",
            "--no-owner",
            "--no-privileges",
            f"{engine.BACKUP_MOUNT}/{backup.file}",
        ],
        DUMP_TIMEOUT_S,
    )
    if done.exit_code != 0:
        raise Refused(
            "InternalServerError",
            "The restore did not finish, so the database may be partly changed. Restore again.",
            500,
        )
    rows.touch(call, database)
    work_id = await work.record(
        call, database.scope, "RESTORE_AUTONOMOUS_DATABASE", shape.ocid(KIND, database.id)
    )
    return render.reply(call, render.database(database), 202, work=work_id)


async def drop_for(session: AsyncSession, database_id: int, now: datetime) -> None:
    """Marks the backups of a removed database DELETED. Their files went with its backup volume."""
    await session.execute(
        update(OracleSqlBackup)
        .where(
            OracleSqlBackup.database_id == database_id,
            OracleSqlBackup.state.in_(("CREATING", "ACTIVE")),
        )
        .values(state="DELETED", deleted_at=now, file=None, size_bytes=None, updated_at=now)
    )
