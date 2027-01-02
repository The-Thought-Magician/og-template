"""Firestore's admin calls: databases, composite indexes, field settings (indexing and TTL) and
long-running operations, as handlers on the JSON form of the requests.

A call that moves data through Cloud Storage (import and export), keeps change streams, or issues
MongoDB or user credentials is refused here with the cloud's error and a plain sentence.
The field settings are kept and shown, and the TTL settings delete documents through `sweep`; the
query engine does not read the index settings, because it scans.
"""

import json
import logging
import re
import secrets
import uuid
from datetime import datetime
from typing import Any, cast

from sqlalchemy import delete, select
from sqlalchemy.engine import CursorResult
from sqlalchemy.ext.asyncio import AsyncSession

from app.cloud.call import Call, Refused
from app.cloud.data import google_names as n
from app.cloud.data import google_txn as txn
from app.cloud.data import google_values as v
from app.cloud.data.google_names import Scope
from app.cloud.data.tables_firestore import FirestoreBackupSchedule
from app.cloud.data.tables_google import (
    FirestoreDatabaseRow,
    FirestoreDocument,
    FirestoreFieldConfig,
    FirestoreIndex,
    FirestoreOperation,
)

log = logging.getLogger("app.cloud")
PREFIX = "type.googleapis.com/google.firestore.admin.v1."
DEFAULT = "(default)"
DATABASE_ID = re.compile(r"\(default\)|[a-z][a-z0-9-]{3,62}")
LOCATION = re.compile(r"[a-z][a-z0-9-]{1,62}")
PAGE = 100
MAX_PAGE = 1000
DELETE_PROTECTION = ("DELETE_PROTECTION_DISABLED", "DELETE_PROTECTION_ENABLED")
PITR = ("POINT_IN_TIME_RECOVERY_DISABLED", "POINT_IN_TIME_RECOVERY_ENABLED")
IMMUTABLE = ("type", "locationId", "concurrencyMode", "databaseEdition", "realtimeUpdatesMode")

# Admin calls this server refuses, with the reason the owner reads.
REFUSED: dict[str, str] = {
    "ExportDocuments": "Export writes to Cloud Storage buckets, and this server has none.",
    "ImportDocuments": "Import reads from Cloud Storage buckets, and this server has none.",
    "CreateChangeStream": "Change streams to BigQuery are not built on this server.",
    "GetChangeStream": "Change streams to BigQuery are not built on this server.",
    "ListChangeStreams": "Change streams to BigQuery are not built on this server.",
    "DeleteChangeStream": "Change streams to BigQuery are not built on this server.",
    "CreateUserCreds": "MongoDB-compatible user credentials are not built on this server.",
    "GetUserCreds": "MongoDB-compatible user credentials are not built on this server.",
    "ListUserCreds": "MongoDB-compatible user credentials are not built on this server.",
    "EnableUserCreds": "MongoDB-compatible user credentials are not built on this server.",
    "DisableUserCreds": "MongoDB-compatible user credentials are not built on this server.",
    "ResetUserPassword": "MongoDB-compatible user credentials are not built on this server.",
    "DeleteUserCreds": "MongoDB-compatible user credentials are not built on this server.",
    "ListLocations": "Locations are Google's regions; this server has one place and lists none.",
    "GetLocation": "Locations are Google's regions; this server has one place and lists none.",
}


def _mask(request: dict[str, Any]) -> list[str]:
    """The paths of an update mask. REST sends it as a comma-joined text, or as a FieldMask."""
    mask = request.get("updateMask") or []
    if isinstance(mask, str):
        return [path for path in mask.split(",") if path]
    if isinstance(mask, dict):
        return list(mask.get("fieldPaths") or mask.get("paths") or [])
    return list(mask)


def _canonical(value: Any) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"))


def _time(moment: datetime) -> str:
    return v.time_text(moment)


def _project_of(name: str) -> str:
    return n.database_of(name).split("/databases/")[0]


def _db_name(project: str, database_id: str) -> str:
    return f"{project}/databases/{database_id}"


def _database_id(name: str) -> str:
    # The routes build a database name as projects/PROJECT/databases/DATABASE.
    return name.rpartition("/databases/")[2]


def _check_database(name: str, caller: Scope) -> str:
    """The database name, checked against the key's prefix."""
    database = n.database_of(name)
    n.allowed(caller.firestore_prefix, n.database_id(database))
    return database


def database_json(
    project: str, database_id: str, row: FirestoreDatabaseRow | None, now: datetime
) -> dict[str, Any]:
    """The database as the client reads it. The default database without a row is shown with
    the settings a new database gets, and no row of its own."""
    body = (
        dict(row.body)
        if row is not None
        else {
            "type": "FIRESTORE_NATIVE",
            "databaseEdition": "STANDARD",
            "concurrencyMode": "OPTIMISTIC",
            "deleteProtectionState": DELETE_PROTECTION[0],
            "pointInTimeRecoveryEnablement": PITR[0],
            "freeTier": False,
        }
    )
    body["name"] = _db_name(project, database_id)
    body["etag"] = row.etag if row is not None else "default"
    body["createTime"] = _time(row.create_time if row is not None else now)
    body["updateTime"] = _time(row.update_time if row is not None else now)
    return body


async def _database_row(
    session: AsyncSession, project: str, database_id: str
) -> FirestoreDatabaseRow | None:
    return await session.scalar(
        select(FirestoreDatabaseRow).where(
            FirestoreDatabaseRow.project == project,
            FirestoreDatabaseRow.database_id == database_id,
        )
    )


async def _operation(call: Call, database: str, kind: str, response: Any) -> dict[str, Any]:
    """A finished operation, kept so that the client can read it again."""
    name = f"{database}/operations/{secrets.token_hex(12)}"
    body = {
        "name": name,
        "metadata": {"@type": f"{PREFIX}{kind}", "startTime": _time(call.now)},
        "done": True,
        "response": response,
    }
    call.session.add(
        FirestoreOperation(name=name, database=database, body=body, create_time=call.now)
    )
    await call.session.flush()
    return body


def _page(request: dict[str, Any]) -> tuple[int, str | None]:
    try:
        size = min(max(int(request.get("pageSize") or PAGE), 1), MAX_PAGE)
    except (TypeError, ValueError):
        raise n.bad("A page size is a whole number.") from None
    token = request.get("pageToken")
    if not token:
        return size, None
    try:
        return size, v.b64(token).decode()
    except UnicodeDecodeError:
        raise n.bad("A page token is not one this server gave out.") from None


def _next_token(rows: list[Any], size: int, key: Any) -> str:
    if len(rows) <= size:
        return ""
    return v.b64_text(str(key(rows[size - 1])).encode())


def _no_filter(request: dict[str, Any]) -> None:
    if request.get("filter"):
        raise Refused("UNIMPLEMENTED", "Filtering this list is not built on this server.", 501)


# Databases.


async def create_database(call: Call, caller: Scope, request: dict[str, Any]) -> dict[str, Any]:
    # The route builds the parent as projects/PROJECT.
    project = request.get("parent", "")
    database_id = request.get("databaseId", "")
    if not DATABASE_ID.fullmatch(database_id):
        raise n.bad("A database ID is (default) or 4 to 63 lower case letters, digits or dashes.")
    n.allowed(caller.firestore_prefix, database_id)
    given = request.get("database") or {}
    _check_create(given)
    await call.session.execute(txn.LOCK, {"key": f"firestore-admin:db:{project}/{database_id}"})
    if await _database_row(call.session, project, database_id) is not None:
        raise Refused("ALREADY_EXISTS", "A database with this ID already exists.", 409)
    body = {
        "type": "FIRESTORE_NATIVE",
        "databaseEdition": "STANDARD",
        "realtimeUpdatesMode": "REALTIME_UPDATES_MODE_ENABLED",
        "freeTier": False,
        "appEngineIntegrationMode": "DISABLED",
        "uid": str(uuid.uuid4()),
        "locationId": given["locationId"],
        "concurrencyMode": given.get("concurrencyMode", "OPTIMISTIC"),
        "deleteProtectionState": given.get("deleteProtectionState", DELETE_PROTECTION[0]),
        "pointInTimeRecoveryEnablement": given.get("pointInTimeRecoveryEnablement", PITR[0]),
    }
    for key in ("appEngineIntegrationMode", "firestoreDataAccessMode"):
        if key in given:
            body[key] = given[key]
    row = FirestoreDatabaseRow(
        project=project,
        database_id=database_id,
        body=body,
        etag=secrets.token_hex(8),
        create_time=call.now,
        update_time=call.now,
    )
    call.session.add(row)
    await call.session.flush()
    shown = database_json(project, database_id, row, call.now)
    return await _operation(call, shown["name"], "CreateDatabaseMetadata", shown)


def _check_create(given: dict[str, Any]) -> None:
    if not given.get("locationId") or not LOCATION.fullmatch(given["locationId"]):
        raise n.bad("A database needs a location ID, such as nam5 or us-central1.")
    if given.get("type", "FIRESTORE_NATIVE") != "FIRESTORE_NATIVE":
        raise Refused("UNIMPLEMENTED", "Datastore mode databases are not built here.", 501)
    if given.get("databaseEdition", "STANDARD") != "STANDARD":
        raise Refused("UNIMPLEMENTED", "The Enterprise edition is not built on this server.", 501)
    _check_delete_protection(given.get("deleteProtectionState", DELETE_PROTECTION[0]))
    _check_pitr(given.get("pointInTimeRecoveryEnablement", PITR[0]))
    if given.get("concurrencyMode", "OPTIMISTIC") not in (
        "OPTIMISTIC",
        "PESSIMISTIC",
        "OPTIMISTIC_WITH_ENTITY_GROUPS",
        "CONCURRENCY_MODE_UNSPECIFIED",
    ):
        raise n.bad("The concurrency mode is not one the server knows.")


def _check_delete_protection(value: Any) -> None:
    if value not in DELETE_PROTECTION:
        raise n.bad("The delete protection state is not one the server knows.")


def _check_pitr(value: Any) -> None:
    if value not in PITR:
        raise n.bad("The point-in-time recovery setting is not one the server knows.")


async def get_database(call: Call, caller: Scope, request: dict[str, Any]) -> dict[str, Any]:
    name = request.get("name", "")
    _check_database(name, caller)
    project, database_id = _project_and_id(name)
    row = await _database_row(call.session, project, database_id)
    if row is None and database_id != DEFAULT:
        raise n.missing(f"Database {name} is not found.")
    return database_json(project, database_id, row, call.now)


def _project_and_id(name: str) -> tuple[str, str]:
    return _project_of(name), _database_id(n.database_of(name))


async def list_databases(call: Call, caller: Scope, request: dict[str, Any]) -> dict[str, Any]:
    # The route builds the parent as projects/PROJECT.
    parent = request.get("parent", "")
    rows = await n.listed(
        call.session,
        select(FirestoreDatabaseRow)
        .where(FirestoreDatabaseRow.project == parent)
        .order_by(FirestoreDatabaseRow.database_id),
        "databases",
    )
    found = {row.database_id: row for row in rows}
    ids = sorted(set(found) | {DEFAULT})
    shown = [
        database_json(parent, database_id, found.get(database_id), call.now)
        for database_id in ids
        if caller.firestore_prefix is None or database_id.startswith(caller.firestore_prefix)
    ]
    return {"databases": shown, "unreachable": []}


async def patch_database(call: Call, caller: Scope, request: dict[str, Any]) -> dict[str, Any]:
    name = request.get("name", "")
    database = _check_database(name, caller)
    project, database_id = _project_and_id(name)
    given = request.get("database") or {}
    paths = _mask(request)
    # The row is locked, so two parallel patches cannot both pass the same etag check.
    await call.session.execute(txn.LOCK, {"key": f"firestore-admin:db:{project}/{database_id}"})
    row = await _database_row(call.session, project, database_id)
    if row is None:
        raise n.missing(f"Database {name} is not found.")
    if given.get("etag") and given["etag"] != row.etag:
        raise Refused("ABORTED", "The database changed since it was read.", 409)
    if any(path in IMMUTABLE for path in paths):
        raise n.bad("That setting cannot be changed after the database is created.")
    allowed = {
        "deleteProtectionState",
        "pointInTimeRecoveryEnablement",
        "appEngineIntegrationMode",
        "firestoreDataAccessMode",
    }
    if not paths or any(path not in allowed for path in paths):
        raise n.bad("Only delete protection, point-in-time recovery and access modes can change.")
    if "pointInTimeRecoveryEnablement" in paths:
        _check_pitr(given.get("pointInTimeRecoveryEnablement"))
    if "deleteProtectionState" in paths:
        _check_delete_protection(given.get("deleteProtectionState"))
    body = dict(row.body)
    for path in paths:
        body[path] = given.get(path, body.get(path))
    row.body = body
    row.etag = secrets.token_hex(8)
    row.update_time = call.now
    await call.session.flush()
    shown = database_json(project, database_id, row, call.now)
    return await _operation(call, database, "UpdateDatabaseMetadata", shown)


async def delete_database(call: Call, caller: Scope, request: dict[str, Any]) -> dict[str, Any]:
    name = request.get("name", "")
    database = _check_database(name, caller)
    project, database_id = _project_and_id(name)
    await call.session.execute(txn.LOCK, {"key": f"firestore-admin:db:{project}/{database_id}"})
    row = await _database_row(call.session, project, database_id)
    if row is None and database_id != DEFAULT:
        raise n.missing(f"Database {name} is not found.")
    if row is not None:
        if request.get("etag") and request["etag"] != row.etag:
            raise Refused("ABORTED", "The database changed since it was read.", 409)
        if row.body.get("deleteProtectionState") == "DELETE_PROTECTION_ENABLED":
            raise Refused("FAILED_PRECONDITION", "Delete protection is on; turn it off first.", 400)
    shown = database_json(project, database_id, row, call.now)
    # Backups are kept after their database goes: they expire on their own.
    for model in (
        FirestoreDocument,
        FirestoreIndex,
        FirestoreFieldConfig,
        FirestoreOperation,
        FirestoreBackupSchedule,
    ):
        await call.session.execute(delete(model).where(model.database == database))
    if row is not None:
        await call.session.delete(row)
        await call.session.flush()
    return await _operation(call, database, "DeleteDatabaseMetadata", shown)


async def bulk_delete_documents(
    call: Call, caller: Scope, request: dict[str, Any]
) -> dict[str, Any]:
    name = request.get("name", "")
    database = _check_database(name, caller)
    groups = request.get("collectionIds") or []
    if len(groups) > n.MAX_LIST:
        raise Refused(
            "RESOURCE_EXHAUSTED", f"A bulk delete names at most {n.MAX_LIST} collections.", 429
        )
    if request.get("namespaceIds"):
        raise Refused("UNIMPLEMENTED", "Namespaces are not built on this server.", 501)
    stmt = delete(FirestoreDocument).where(FirestoreDocument.database == database)
    if groups:
        stmt = stmt.where(FirestoreDocument.collection_id.in_(groups))
    result = cast(CursorResult[Any], await call.session.execute(stmt))
    count = int(result.rowcount or 0)
    # The count goes to the log only: the operation's answer is empty, as the discovery text has it.
    log.info("bulk delete removed %d documents", count)
    return await _operation(call, database, "BulkDeleteDocumentsMetadata", {})


# Operations.


def _operation_name(name: str) -> str:
    # The routes build the name as projects/P/databases/D/operations/O.
    return name.rpartition("/operations/")[0]


async def _op_row(session: AsyncSession, name: str) -> FirestoreOperation:
    row = await session.scalar(select(FirestoreOperation).where(FirestoreOperation.name == name))
    if row is None:
        raise n.missing(f"Operation {name} is not found.")
    return row


async def get_operation(call: Call, caller: Scope, request: dict[str, Any]) -> dict[str, Any]:
    name = request.get("name", "")
    _check_database(name, caller)
    _operation_name(name)
    return (await _op_row(call.session, name)).body


async def list_operations(call: Call, caller: Scope, request: dict[str, Any]) -> dict[str, Any]:
    name = request.get("name", "")
    database = _check_database(name.removesuffix("/operations"), caller)
    _no_filter(request)
    size, after = _page(request)
    stmt = (
        select(FirestoreOperation)
        .where(FirestoreOperation.database == database)
        .order_by(FirestoreOperation.name)
        .limit(size + 1)
    )
    if after is not None:
        stmt = stmt.where(FirestoreOperation.name > after)
    rows = list((await call.session.execute(stmt)).scalars().all())
    return {
        "operations": [row.body for row in rows[:size]],
        "nextPageToken": _next_token(rows, size, lambda row: row.name),
    }


async def delete_operation(call: Call, caller: Scope, request: dict[str, Any]) -> dict[str, Any]:
    name = request.get("name", "")
    _check_database(name, caller)
    row = await _op_row(call.session, name)
    await call.session.delete(row)
    await call.session.flush()
    return {}


async def cancel_operation(call: Call, caller: Scope, request: dict[str, Any]) -> dict[str, Any]:
    name = request.get("name", "")
    _check_database(name, caller)
    await _op_row(call.session, name)
    raise Refused("FAILED_PRECONDITION", "The operation is already done; nothing to cancel.", 400)


ADMIN = {
    "CreateDatabase": create_database,
    "GetDatabase": get_database,
    "ListDatabases": list_databases,
    "UpdateDatabase": patch_database,
    "DeleteDatabase": delete_database,
    "BulkDeleteDocuments": bulk_delete_documents,
    "GetOperation": get_operation,
    "ListOperations": list_operations,
    "DeleteOperation": delete_operation,
    "CancelOperation": cancel_operation,
}
