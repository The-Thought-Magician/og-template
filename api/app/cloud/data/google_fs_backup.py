"""Firestore backups and backup schedules, kept in our own tables.

A schedule copies its database once a day (daily), or once a week on its day (weekly), at 00:00
UTC, and the copy is kept for the schedule's retention, at most 14 weeks. A database has at most
one schedule of each kind. A backup is made at once by the sweep, so it is READY the moment it
exists; the cloud's backups are made in the background and may be CREATING for a while.

Every call here is refused while FIRESTORE_BACKUPS_ENABLED is not true. The copy is of the
documents, the composite indexes and the field settings, read one table at a time, so a write
during a copy can leave the copy a few writes apart (ours; the cloud's copy is not described in
the sources read here).
"""

import logging
import re
import secrets
import uuid
from datetime import datetime, timedelta
from typing import Any

from sqlalchemy import Text, cast, delete, func, insert, literal, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import InstrumentedAttribute
from sqlalchemy.sql.elements import ColumnElement

from app.cloud.call import Call, Refused
from app.cloud.data import google_fs_admin as fs_admin
from app.cloud.data import google_names as n
from app.cloud.data import google_txn as txn
from app.cloud.data import google_values as v
from app.cloud.data.google_names import Scope
from app.cloud.data.settings_firestore import load
from app.cloud.data.tables_firestore import (
    FirestoreBackup,
    FirestoreBackupDocument,
    FirestoreBackupField,
    FirestoreBackupIndex,
    FirestoreBackupSchedule,
)
from app.cloud.data.tables_google import FirestoreDocument, FirestoreFieldConfig, FirestoreIndex

log = logging.getLogger("app.cloud")

DEFAULT = fs_admin.DEFAULT
DAYS = ("MONDAY", "TUESDAY", "WEDNESDAY", "THURSDAY", "FRIDAY", "SATURDAY", "SUNDAY")
MAX_RETENTION = timedelta(weeks=14)
# The location of a backup of the default database, which has no row to say where it is.
DEFAULT_LOCATION = "us"
DURATION = re.compile(r"(\d{1,12})(?:\.(\d{1,9}))?s")
BACKUP = re.compile(r"projects/([^/]+)/locations/([^/]+)/backups/([^/]+)")
BACKUP_FILTER = re.compile(r'\s*database_uid\s*=\s*"?([^"\s]+)"?\s*')
SCHEDULE_PATHS = ("retention", "dailyRecurrence", "weeklyRecurrence")


def enabled() -> None:
    """Refuses every backup call while the owner has not turned backups on."""
    if not load().firestore_backups_enabled:
        raise Refused(
            "UNAVAILABLE",
            "Firestore backups are off on this server. The owner turns them on with "
            "FIRESTORE_BACKUPS_ENABLED=true.",
            503,
        )


def parse_retention(text: Any) -> timedelta:
    """A duration such as 604800s, above zero and at most 14 weeks."""
    found = DURATION.fullmatch(text) if isinstance(text, str) else None
    if found is None:
        raise n.bad("A retention is a duration in seconds, such as 604800s.")
    seconds = int(found.group(1)) + (
        int(found.group(2).ljust(9, "0")) / 1e9 if found.group(2) else 0
    )
    delta = timedelta(seconds=seconds)
    if delta <= timedelta(0) or delta > MAX_RETENTION:
        raise n.bad("A retention is more than zero and at most 14 weeks.")
    return delta


def _recurrence(body: dict[str, Any]) -> tuple[str, dict[str, Any]]:
    """The kind of the schedule and its recurrence body. One recurrence of the two, only."""
    daily, weekly = "dailyRecurrence" in body, "weeklyRecurrence" in body
    if daily == weekly:
        raise n.bad("A backup schedule has one recurrence: a daily one or a weekly one.")
    if daily:
        return "daily", {"dailyRecurrence": {}}
    day = (body.get("weeklyRecurrence") or {}).get("day", "")
    if day not in DAYS:
        raise n.bad("A weekly recurrence has a day of the week, not an unspecified one.")
    return "weekly", {"weeklyRecurrence": {"day": day}}


def _database_of_parent(name: str, caller: Scope) -> str:
    return fs_admin._check_database(name, caller)


async def _database_exists(session: AsyncSession, database: str) -> None:
    project, database_id = database.split("/databases/")
    if database_id == DEFAULT:
        return
    if await fs_admin._database_row(session, project, database_id) is None:
        raise n.missing(f"Database {database} is not found.")


def schedule_json(row: FirestoreBackupSchedule) -> dict[str, Any]:
    return {
        **row.body,
        "name": f"{row.database}/backupSchedules/{row.schedule_id}",
        "createTime": v.time_text(row.create_time),
        "updateTime": v.time_text(row.update_time),
    }


async def _schedule_row(session: AsyncSession, name: str) -> FirestoreBackupSchedule:
    # The routes build the name as projects/P/databases/D/backupSchedules/S.
    database, _, schedule_id = name.rpartition("/backupSchedules/")
    row = await session.scalar(
        select(FirestoreBackupSchedule).where(
            FirestoreBackupSchedule.database == database,
            FirestoreBackupSchedule.schedule_id == schedule_id,
        )
    )
    if row is None:
        raise n.missing(f"Backup schedule {name} is not found.")
    return row


async def create_schedule(call: Call, caller: Scope, request: dict[str, Any]) -> dict[str, Any]:
    enabled()
    database = _database_of_parent(request.get("parent", ""), caller)
    await _database_exists(call.session, database)
    given = request.get("backupSchedule") or {}
    kind, recurrence = _recurrence(given)
    retention = given.get("retention")
    parse_retention(retention)
    await call.session.execute(txn.LOCK, {"key": f"firestore-backup:schedule:{database}"})
    taken = await call.session.scalar(
        select(FirestoreBackupSchedule.id).where(
            FirestoreBackupSchedule.database == database, FirestoreBackupSchedule.kind == kind
        )
    )
    if taken is not None:
        raise Refused("ALREADY_EXISTS", f"This database already has a {kind} backup schedule.", 409)
    row = FirestoreBackupSchedule(
        database=database,
        schedule_id=secrets.token_hex(8),
        kind=kind,
        body={"retention": retention, **recurrence},
        create_time=call.now,
        update_time=call.now,
    )
    call.session.add(row)
    await call.session.flush()
    return schedule_json(row)


async def get_schedule(call: Call, caller: Scope, request: dict[str, Any]) -> dict[str, Any]:
    enabled()
    name = request.get("name", "")
    _database_of_parent(name, caller)
    return schedule_json(await _schedule_row(call.session, name))


async def list_schedules(call: Call, caller: Scope, request: dict[str, Any]) -> dict[str, Any]:
    enabled()
    database = _database_of_parent(request.get("parent", ""), caller)
    rows = (
        await call.session.execute(
            select(FirestoreBackupSchedule)
            .where(FirestoreBackupSchedule.database == database)
            .order_by(FirestoreBackupSchedule.kind)
        )
    ).scalars()
    return {"backupSchedules": [schedule_json(row) for row in rows]}


async def update_schedule(call: Call, caller: Scope, request: dict[str, Any]) -> dict[str, Any]:
    """Changes the retention, or the day of a weekly schedule. A schedule keeps its kind: a daily
    one stays daily, so a change of kind is refused (ours; the sources do not say)."""
    enabled()
    name = request.get("name", "")
    database = _database_of_parent(name, caller)
    # The same lock as create, so a change cannot overwrite a parallel one.
    await call.session.execute(txn.LOCK, {"key": f"firestore-backup:schedule:{database}"})
    row = await _schedule_row(call.session, name)
    given = request.get("backupSchedule") or {}
    paths = n.mask_paths(request.get("updateMask")) or [
        path for path in SCHEDULE_PATHS if path in given
    ]
    if not paths or any(path not in SCHEDULE_PATHS for path in paths):
        raise n.bad("A backup schedule changes retention, dailyRecurrence or weeklyRecurrence.")
    body = dict(row.body)
    for path in paths:
        if path == "retention":
            parse_retention(given.get("retention"))
            body["retention"] = given["retention"]
            continue
        kind, recurrence = _recurrence({path: given.get(path)})
        if kind != row.kind:
            raise n.bad("A schedule keeps its kind. Make a new schedule of the other kind.")
        body.update(recurrence)
    row.body = body
    row.update_time = call.now
    await call.session.flush()
    return schedule_json(row)


async def delete_schedule(call: Call, caller: Scope, request: dict[str, Any]) -> dict[str, Any]:
    """Removes the schedule. The backups it made are kept until they expire."""
    enabled()
    database = _database_of_parent(request.get("name", ""), caller)
    await call.session.execute(txn.LOCK, {"key": f"firestore-backup:schedule:{database}"})
    row = await _schedule_row(call.session, request.get("name", ""))
    await call.session.delete(row)
    await call.session.flush()
    return {}


# Backups.


def backup_json(row: FirestoreBackup) -> dict[str, Any]:
    return {
        "name": row.name,
        "database": row.database,
        "databaseUid": row.database_uid,
        "snapshotTime": v.time_text(row.snapshot_time),
        "expireTime": v.time_text(row.expire_time),
        "state": row.state,
        "stats": {
            "sizeBytes": str(row.size_bytes),
            "documentCount": str(row.document_count),
            "indexCount": str(row.index_count),
        },
    }


async def backup_row(session: AsyncSession, name: str) -> FirestoreBackup:
    if BACKUP.fullmatch(name) is None:
        raise n.bad("A backup is projects/P/locations/L/backups/B.")
    row = await session.scalar(select(FirestoreBackup).where(FirestoreBackup.name == name))
    if row is None:
        raise n.missing(f"Backup {name} is not found.")
    return row


def _visible(caller: Scope, row: FirestoreBackup) -> bool:
    database_id = n.database_id(row.database)
    return caller.firestore_prefix is None or database_id.startswith(caller.firestore_prefix)


async def get_backup(call: Call, caller: Scope, request: dict[str, Any]) -> dict[str, Any]:
    enabled()
    row = await backup_row(call.session, request.get("name", ""))
    if not _visible(caller, row):
        raise n.missing(f"Backup {row.name} is not found.")
    return backup_json(row)


async def list_backups(call: Call, caller: Scope, request: dict[str, Any]) -> dict[str, Any]:
    """The backups under a location, or under all of them with '-'. The one filter is
    database_uid with '='."""
    enabled()
    # The route builds the parent as projects/P/locations/L, with L the location or "-".
    _, project, _, location = request.get("parent", "").split("/")
    # autoescape: a project name with % or _ must not match other projects as a pattern.
    stmt = select(FirestoreBackup).where(
        FirestoreBackup.name.startswith(f"projects/{project}/locations/", autoescape=True)
    )
    if location != "-":
        stmt = stmt.where(FirestoreBackup.location == location)
    text = request.get("filter") or ""
    if text:
        match = BACKUP_FILTER.fullmatch(text)
        if match is None:
            raise n.bad("A backup filter is database_uid = VALUE, and nothing else.")
        stmt = stmt.where(FirestoreBackup.database_uid == match.group(1))
    rows = await n.listed(call.session, stmt.order_by(FirestoreBackup.name), "backups")
    shown = [backup_json(row) for row in rows if _visible(caller, row)]
    return {"backups": shown, "unreachable": []}


async def delete_backup(call: Call, caller: Scope, request: dict[str, Any]) -> dict[str, Any]:
    enabled()
    row = await backup_row(call.session, request.get("name", ""))
    if not _visible(caller, row):
        raise n.missing(f"Backup {row.name} is not found.")
    await call.session.delete(row)
    await call.session.flush()
    return {}


# Copies between the database tables and the backup tables.


async def copy_into_backup(session: AsyncSession, database: str, backup_id: int) -> None:
    """Copies the documents, indexes and field settings of a database under a backup. Each table
    is one statement, so nothing is read in Python."""
    await session.execute(
        insert(FirestoreBackupDocument).from_select(
            [
                "backup_id",
                "name",
                "collection",
                "collection_id",
                "fields",
                "create_time",
                "update_time",
            ],
            select(
                literal(backup_id),
                FirestoreDocument.name,
                FirestoreDocument.collection,
                FirestoreDocument.collection_id,
                FirestoreDocument.fields,
                FirestoreDocument.create_time,
                FirestoreDocument.update_time,
            ).where(FirestoreDocument.database == database),
        )
    )
    await session.execute(
        insert(FirestoreBackupIndex).from_select(
            ["backup_id", "collection_group", "index_id", "shape", "body", "create_time"],
            select(
                literal(backup_id),
                FirestoreIndex.collection_group,
                FirestoreIndex.index_id,
                FirestoreIndex.shape,
                FirestoreIndex.body,
                FirestoreIndex.create_time,
            ).where(FirestoreIndex.database == database),
        )
    )
    await session.execute(
        insert(FirestoreBackupField).from_select(
            ["backup_id", "collection_group", "field_path", "body", "update_time"],
            select(
                literal(backup_id),
                FirestoreFieldConfig.collection_group,
                FirestoreFieldConfig.field_path,
                FirestoreFieldConfig.body,
                FirestoreFieldConfig.update_time,
            ).where(FirestoreFieldConfig.database == database),
        )
    )


def _under_database(column: InstrumentedAttribute[str], database: str) -> ColumnElement[str]:
    """A backed-up document's full path or collection path, moved under the new database. The
    paths start with the source database, which has no `/documents` in its id."""
    rest = func.substr(column, func.strpos(column, "/documents") + len("/documents"))
    return func.concat(f"{database}/documents", rest)


async def copy_out_of_backup(session: AsyncSession, backup_id: int, database: str) -> None:
    """Copies a backup's documents, indexes and field settings into a database, which is new."""
    await session.execute(
        insert(FirestoreDocument).from_select(
            [
                "database",
                "name",
                "collection",
                "collection_id",
                "fields",
                "create_time",
                "update_time",
            ],
            select(
                literal(database),
                _under_database(FirestoreBackupDocument.name, database),
                _under_database(FirestoreBackupDocument.collection, database),
                FirestoreBackupDocument.collection_id,
                FirestoreBackupDocument.fields,
                FirestoreBackupDocument.create_time,
                FirestoreBackupDocument.update_time,
            ).where(FirestoreBackupDocument.backup_id == backup_id),
        )
    )
    await session.execute(
        insert(FirestoreIndex).from_select(
            ["database", "collection_group", "index_id", "shape", "body", "create_time"],
            select(
                literal(database),
                FirestoreBackupIndex.collection_group,
                FirestoreBackupIndex.index_id,
                FirestoreBackupIndex.shape,
                FirestoreBackupIndex.body,
                FirestoreBackupIndex.create_time,
            ).where(FirestoreBackupIndex.backup_id == backup_id),
        )
    )
    await session.execute(
        insert(FirestoreFieldConfig).from_select(
            ["database", "collection_group", "field_path", "body", "update_time"],
            select(
                literal(database),
                FirestoreBackupField.collection_group,
                FirestoreBackupField.field_path,
                FirestoreBackupField.body,
                FirestoreBackupField.update_time,
            ).where(FirestoreBackupField.backup_id == backup_id),
        )
    )


async def _stats(session: AsyncSession, backup_id: int) -> tuple[int, int, int]:
    documents = await session.execute(
        select(
            func.count(),
            func.coalesce(
                func.sum(func.octet_length(cast(FirestoreBackupDocument.fields, Text))), 0
            ),
        ).where(FirestoreBackupDocument.backup_id == backup_id)
    )
    count, size = documents.one()
    indexes = await session.scalar(
        select(func.count()).where(FirestoreBackupIndex.backup_id == backup_id)
    )
    return int(count), int(size), int(indexes or 0)


async def _make_backup(session: AsyncSession, row: FirestoreBackupSchedule, now: datetime) -> None:
    """One backup of the schedule's database, kept for the schedule's retention."""
    database = row.database
    parent, database_id = database.split("/databases/")
    count = await session.scalar(
        select(func.count())
        .select_from(FirestoreDocument)
        .where(FirestoreDocument.database == database)
    )
    if int(count or 0) > load().firestore_backup_document_limit:
        log.warning("firestore backup skipped: the database has more documents than the limit")
        return
    fs_row = None
    if database_id != DEFAULT:
        fs_row = await fs_admin._database_row(session, parent, database_id)
    shown = fs_admin.database_json(parent, database_id, fs_row, now)
    location = shown.get("locationId") or DEFAULT_LOCATION
    backup = FirestoreBackup(
        name=f"{parent}/locations/{location}/backups/{uuid.uuid4().hex}",
        database=database,
        database_uid=shown.get("uid", ""),
        location=location,
        state="READY",
        schedule_id=row.schedule_id,
        snapshot_time=now,
        expire_time=now + parse_retention(row.body["retention"]),
        document_count=0,
        index_count=0,
        size_bytes=0,
        body={"database": shown, "retention": row.body["retention"]},
    )
    session.add(backup)
    await session.flush()
    await copy_into_backup(session, database, backup.id)
    backup.document_count, backup.size_bytes, backup.index_count = await _stats(session, backup.id)
    await session.flush()


async def sweep(session: AsyncSession, now: datetime) -> None:
    """Expires the backups past their retention, and makes each schedule's backup once its day
    has come. The backups are made only while the owner has turned them on."""
    await session.execute(delete(FirestoreBackup).where(FirestoreBackup.expire_time <= now))
    if not load().firestore_backups_enabled:
        return
    rows = (await session.execute(select(FirestoreBackupSchedule))).scalars().all()
    slot = now.replace(hour=0, minute=0, second=0, microsecond=0)
    for row in rows:
        if row.create_time > slot:
            continue
        if row.kind == "weekly" and DAYS[slot.weekday()] != row.body["weeklyRecurrence"]["day"]:
            continue
        if row.last_run is not None and row.last_run >= slot:
            continue
        row.last_run = now
        await _make_backup(session, row, now)
    await session.flush()


ADMIN_BACKUPS = {
    "CreateBackupSchedule": create_schedule,
    "GetBackupSchedule": get_schedule,
    "ListBackupSchedules": list_schedules,
    "UpdateBackupSchedule": update_schedule,
    "DeleteBackupSchedule": delete_schedule,
    "GetBackup": get_backup,
    "ListBackups": list_backups,
    "DeleteBackup": delete_backup,
}
