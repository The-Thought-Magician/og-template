"""Firestore clone and restore: a new database made from a backup kept in our tables.

Restore takes a named backup. Clone takes a snapshot time of a database, and it works only when a
backup of that database was taken at that exact time and is not yet expired: the cloud's clone
reads past versions of the data, and this server keeps none apart from the backups. The new
database gets the settings the source had when the backup was taken, the documents, the composite
indexes and the field settings. It is ready when the answer comes; the operation is already done.
"""

import secrets
import uuid
from typing import Any

from sqlalchemy import select

from app.cloud.call import Call, Refused
from app.cloud.data import google_fs_admin as fs_admin
from app.cloud.data import google_fs_backup as backup
from app.cloud.data import google_names as n
from app.cloud.data import google_txn as txn
from app.cloud.data import google_values as v
from app.cloud.data.google_names import Scope
from app.cloud.data.tables_firestore import FirestoreBackup
from app.cloud.data.tables_google import FirestoreDatabaseRow

# The fields of a database the server sets itself; a new database gets its own.
OUTPUT_FIELDS = (
    "name",
    "etag",
    "createTime",
    "updateTime",
    "deleteTime",
    "previousId",
    "uid",
    "sourceInfo",
    "freeTier",
    "keyPrefix",
)


def _new_id(database_id: Any, caller: Scope) -> str:
    if not isinstance(database_id, str) or not fs_admin.DATABASE_ID.fullmatch(database_id):
        raise n.bad("A database ID is (default) or 4 to 63 lower case letters, digits or dashes.")
    n.allowed(caller.firestore_prefix, database_id)
    return database_id


def _encryption_ok(request: dict[str, Any]) -> None:
    """Customer-managed keys are not built here; the default and the source's own are."""
    config = request.get("encryptionConfig") or {}
    if "customerManagedEncryption" in config:
        raise Refused(
            "UNIMPLEMENTED", "Customer-managed encryption keys are not built on this server.", 501
        )


async def _new_database(
    call: Call,
    parent: str,
    database_id: str,
    row: FirestoreBackup,
    source: dict[str, Any],
    kind: str,
    source_info: Any,
) -> dict[str, Any]:
    """Creates the database from the backup's copy and answers a finished operation."""
    await call.session.execute(txn.LOCK, {"key": f"firestore-admin:db:{parent}/{database_id}"})
    if await fs_admin._database_row(call.session, parent, database_id) is not None:
        raise Refused("ALREADY_EXISTS", "A database with this ID already exists.", 409)
    body = {key: value for key, value in source.items() if key not in OUTPUT_FIELDS}
    body["uid"] = str(uuid.uuid4())
    if source_info is not None:
        body["sourceInfo"] = source_info
    fs_row = FirestoreDatabaseRow(
        project=parent,
        database_id=database_id,
        body=body,
        etag=secrets.token_hex(8),
        create_time=call.now,
        update_time=call.now,
    )
    call.session.add(fs_row)
    await call.session.flush()
    database = f"{parent}/databases/{database_id}"
    await backup.copy_out_of_backup(call.session, row.id, database)
    shown = fs_admin.database_json(parent, database_id, fs_row, call.now)
    return await fs_admin._operation(call, database, kind, shown)


async def restore_database(call: Call, caller: Scope, request: dict[str, Any]) -> dict[str, Any]:
    backup.enabled()
    parent = request.get("parent", "")
    database_id = _new_id(request.get("databaseId"), caller)
    _encryption_ok(request)
    row = await backup.backup_row(call.session, request.get("backup", ""))
    if not backup._visible(caller, row):
        raise n.missing(f"Backup {row.name} is not found.")
    if not row.name.startswith(f"{parent}/locations/"):
        raise n.bad("A backup is restored into its own project.")
    # Locked until the copy ends, so a sweep cannot expire the backup half way through.
    await n.lock_row_of(call.session, FirestoreBackup, row.id)
    if row.state != "READY" or row.expire_time <= call.now:
        raise Refused("FAILED_PRECONDITION", "The backup is not ready, or it has expired.", 400)
    source_info = {"backup": {"backup": row.name}}
    return await _new_database(
        call, parent, database_id, row, row.body["database"], "RestoreDatabaseMetadata", source_info
    )


async def clone_database(call: Call, caller: Scope, request: dict[str, Any]) -> dict[str, Any]:
    backup.enabled()
    parent = request.get("parent", "")
    database_id = _new_id(request.get("databaseId"), caller)
    _encryption_ok(request)
    snapshot = request.get("pitrSnapshot") or {}
    source = snapshot.get("database", "")
    source_db = fs_admin._check_database(source, caller)
    if not source.startswith(f"{parent}/databases/"):
        raise n.bad("A clone is made within its own project.")
    when = v.micros_of(snapshot.get("snapshotTime"))
    row = await call.session.scalar(
        select(FirestoreBackup)
        .where(
            FirestoreBackup.database == source_db,
            FirestoreBackup.snapshot_time == when,
            FirestoreBackup.state == "READY",
        )
        .order_by(FirestoreBackup.id.desc())
        .limit(1)
    )
    if row is not None:
        await n.lock_row_of(call.session, FirestoreBackup, row.id)
    if row is None or row.expire_time <= call.now:
        raise Refused(
            "FAILED_PRECONDITION",
            "Cloning needs a snapshot time of a backup that is kept. Clones at other times "
            "need past versions, which this server does not keep.",
            400,
        )
    return await _new_database(
        call, parent, database_id, row, row.body["database"], "CloneDatabaseMetadata", None
    )


ADMIN_CLONE = {"CloneDatabase": clone_database, "RestoreDatabase": restore_database}
