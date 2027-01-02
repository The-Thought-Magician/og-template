"""Firestore's composite indexes and field settings (indexing and TTL), as handlers on the JSON form
of the requests, and the TTL sweep.

The index and field calls live here, apart from the database calls in google_fs_admin, to keep each
file short. The field settings are kept and shown; the query engine does not read the index
settings,
because it scans. A TTL setting deletes documents through `sweep`.
"""

import re
import secrets
from datetime import datetime
from typing import Any

from sqlalchemy import func, select, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.cloud.call import Call, Refused
from app.cloud.data import google_names as n
from app.cloud.data import google_txn as txn
from app.cloud.data.google_fs_admin import (
    _canonical,
    _check_database,
    _mask,
    _next_token,
    _no_filter,
    _operation,
    _page,
    _time,
)
from app.cloud.data.google_names import Scope
from app.cloud.data.tables_google import FirestoreFieldConfig, FirestoreIndex

FIELD_PATH_OK = re.compile(r"[^.\[\]*`/]+(\.[^.\[\]*`/]+)*")
SCOPES = ("COLLECTION", "COLLECTION_GROUP", "COLLECTION_RECURSIVE")
ORDERS = ("ASCENDING", "DESCENDING")
ARRAYS = ("CONTAINS",)
DENSITIES = ("SPARSE_ALL", "SPARSE_ANY", "DENSE")
API_SCOPES = ("ANY_API", "DATASTORE_MODE_API", "MONGODB_COMPATIBLE_API")
MAX_INDEX_FIELDS = 100
MAX_INDEXES = 200
SWEEP_BATCH = 500

# Composite indexes.


def _collection_group(parent: str) -> tuple[str, str]:
    # The routes build the parent as projects/P/databases/D/collectionGroups/C.
    database, _, group = parent.rpartition("/collectionGroups/")
    return database, group


def _index_name(database: str, group: str, index_id: str) -> str:
    return f"{database}/collectionGroups/{group}/indexes/{index_id}"


def _shape(body: dict[str, Any]) -> str:
    """The definition without the output fields, as one canonical text."""
    keep = {
        k: body.get(k)
        for k in ("queryScope", "fields", "apiScope", "density", "multikey", "unique")
    }
    return _canonical(keep)


def _check_index(body: dict[str, Any]) -> None:
    if body.get("queryScope") not in SCOPES:
        raise n.bad(
            "A composite index needs a query scope: COLLECTION, COLLECTION_GROUP or "
            "COLLECTION_RECURSIVE."
        )
    fields = body.get("fields") or []
    if not fields or len(fields) > MAX_INDEX_FIELDS:
        raise n.bad(f"A composite index has 1 to {MAX_INDEX_FIELDS} fields.")
    if body.get("density", "SPARSE_ALL") not in DENSITIES:
        raise n.bad("The density of the index is not one the server knows.")
    if body.get("apiScope", "ANY_API") not in API_SCOPES:
        raise n.bad("The API scope of the index is not one the server knows.")
    if "searchIndexOptions" in body or any(
        "searchConfig" in f or "vectorConfig" in f for f in fields
    ):
        raise Refused("UNIMPLEMENTED", "Search and vector indexes are not built here.", 501)
    for field in fields:
        path = field.get("fieldPath", "")
        if not path or (path != "__name__" and not FIELD_PATH_OK.fullmatch(path)):
            raise n.bad("An index field has a field path that is not valid.")
        kinds = [key for key in ("order", "arrayConfig") if key in field]
        if len(kinds) != 1:
            raise n.bad("An index field is either ordered or array-valued, not both or neither.")
        if "order" in field and field["order"] not in ORDERS:
            raise n.bad("The order of an index field is ASCENDING or DESCENDING.")
        if "arrayConfig" in field and field["arrayConfig"] not in ARRAYS:
            raise n.bad("The array config of an index field is CONTAINS.")


async def create_index(call: Call, caller: Scope, request: dict[str, Any]) -> dict[str, Any]:
    database, group = _collection_group(request.get("parent", ""))
    n.allowed(caller.firestore_prefix, n.database_id(database))
    body = request.get("index") or {}
    _check_index(body)
    shape = _shape(body)
    # The limit counts the whole database, so the lock is the database's, not one group's.
    await call.session.execute(txn.LOCK, {"key": f"firestore-admin:idx:{database}"})
    count = await call.session.scalar(
        select(func.count()).select_from(FirestoreIndex).where(FirestoreIndex.database == database)
    )
    if int(count or 0) >= MAX_INDEXES:
        raise Refused(
            "RESOURCE_EXHAUSTED", f"A database holds at most {MAX_INDEXES} composite indexes.", 429
        )
    same = await call.session.scalar(
        select(FirestoreIndex.id).where(
            FirestoreIndex.database == database,
            FirestoreIndex.collection_group == group,
            FirestoreIndex.shape == shape,
        )
    )
    if same is not None:
        raise Refused("ALREADY_EXISTS", "An index with this definition already exists.", 409)
    index_id = secrets.token_hex(10)
    stored = {
        **{
            k: body[k]
            for k in body
            if k
            in ("queryScope", "fields", "apiScope", "density", "multikey", "unique", "shardCount")
        },
        "name": _index_name(database, group, index_id),
        "state": "READY",
    }
    stored.setdefault("apiScope", "ANY_API")
    stored.setdefault("density", "SPARSE_ALL")
    call.session.add(
        FirestoreIndex(
            database=database,
            collection_group=group,
            index_id=index_id,
            shape=shape,
            body=stored,
            create_time=call.now,
        )
    )
    await call.session.flush()
    return await _operation(call, database, "IndexOperationMetadata", stored)


async def _index_row(session: AsyncSession, name: str) -> FirestoreIndex:
    # The routes build the name as projects/P/databases/D/collectionGroups/C/indexes/I.
    group_path, _, index_id = name.rpartition("/indexes/")
    database, group = _collection_group(group_path)
    row = await session.scalar(
        select(FirestoreIndex).where(
            FirestoreIndex.database == database,
            FirestoreIndex.collection_group == group,
            FirestoreIndex.index_id == index_id,
        )
    )
    if row is None:
        raise n.missing(f"Index {name} is not found.")
    return row


async def get_index(call: Call, caller: Scope, request: dict[str, Any]) -> dict[str, Any]:
    name = request.get("name", "")
    _check_database(name, caller)
    return (await _index_row(call.session, name)).body


async def list_indexes(call: Call, caller: Scope, request: dict[str, Any]) -> dict[str, Any]:
    database, group = _collection_group(request.get("parent", ""))
    n.allowed(caller.firestore_prefix, n.database_id(database))
    _no_filter(request)
    size, after = _page(request)
    stmt = (
        select(FirestoreIndex)
        .where(FirestoreIndex.database == database, FirestoreIndex.collection_group == group)
        .order_by(FirestoreIndex.index_id)
        .limit(size + 1)
    )
    if after is not None:
        stmt = stmt.where(FirestoreIndex.index_id > after)
    rows = list((await call.session.execute(stmt)).scalars().all())
    return {
        "indexes": [row.body for row in rows[:size]],
        "nextPageToken": _next_token(rows, size, lambda row: row.index_id),
    }


async def delete_index(call: Call, caller: Scope, request: dict[str, Any]) -> dict[str, Any]:
    name = request.get("name", "")
    _check_database(name, caller)
    row = await _index_row(call.session, name)
    await call.session.delete(row)
    await call.session.flush()
    return {}


# Field settings: indexing and TTL.


def _field_name(name: str) -> tuple[str, str, str]:
    # The routes build the name as projects/P/databases/D/collectionGroups/C/fields/F.
    group_path, _, field = name.rpartition("/fields/")
    database, group = _collection_group(group_path)
    return database, group, field


def _field_json(name: str, config: dict[str, Any] | None) -> dict[str, Any]:
    body = dict(config or {})
    body["name"] = name
    return body


async def get_field(call: Call, caller: Scope, request: dict[str, Any]) -> dict[str, Any]:
    name = request.get("name", "")
    database, group, path = _field_name(name)
    n.allowed(caller.firestore_prefix, n.database_id(database))
    row = await _field_row(call.session, database, group, path)
    return _field_json(name, row.body if row is not None else None)


async def _field_row(
    session: AsyncSession, database: str, group: str, path: str
) -> FirestoreFieldConfig | None:
    return await session.scalar(
        select(FirestoreFieldConfig).where(
            FirestoreFieldConfig.database == database,
            FirestoreFieldConfig.collection_group == group,
            FirestoreFieldConfig.field_path == path,
        )
    )


async def list_fields(call: Call, caller: Scope, request: dict[str, Any]) -> dict[str, Any]:
    database, group = _collection_group(request.get("parent", "").removesuffix("/fields"))
    n.allowed(caller.firestore_prefix, n.database_id(database))
    _no_filter(request)
    size, after = _page(request)
    stmt = (
        select(FirestoreFieldConfig)
        .where(
            FirestoreFieldConfig.database == database,
            FirestoreFieldConfig.collection_group == group,
        )
        .order_by(FirestoreFieldConfig.field_path)
        .limit(size + 1)
    )
    if after is not None:
        stmt = stmt.where(FirestoreFieldConfig.field_path > after)
    rows = list((await call.session.execute(stmt)).scalars().all())
    shown = [
        _field_json(f"{database}/collectionGroups/{group}/fields/{row.field_path}", row.body)
        for row in rows[:size]
    ]
    return {"fields": shown, "nextPageToken": _next_token(rows, size, lambda r: r.field_path)}


def _check_field(body: dict[str, Any], mask: list[str]) -> None:
    for key in mask:
        if key not in ("indexConfig", "ttlConfig"):
            raise n.bad("Only the index and TTL settings of a field can change.")
    if "ttlConfig" in body and body["ttlConfig"].get("expirationOffset") not in (None, "0s"):
        raise Refused("UNIMPLEMENTED", "A TTL expiration offset is not built on this server.", 501)
    index = body.get("indexConfig") or {}
    for item in index.get("indexes", []):
        _check_index(item)
        if item.get("queryScope") == "COLLECTION_RECURSIVE":
            raise n.bad("A field index has a collection, group or recursive scope of its own.")


async def update_field(call: Call, caller: Scope, request: dict[str, Any]) -> dict[str, Any]:
    name = request.get("name", "")
    database, group, path = _field_name(name)
    n.allowed(caller.firestore_prefix, n.database_id(database))
    body = request.get("field") or {}
    mask = _mask(request)
    if not mask:
        raise n.bad("Name the settings to change in the update mask.")
    _check_field(body, mask)
    await call.session.execute(
        txn.LOCK, {"key": f"firestore-admin:field:{database}/{group}/{path}"}
    )
    row = await _field_row(call.session, database, group, path)
    kept = dict(row.body) if row is not None else {}
    for key in mask:
        if key in body:
            kept[key] = body[key]
        else:
            kept.pop(key, None)
    if "ttlConfig" in kept:
        kept["ttlConfig"] = {"state": "ACTIVE", "expirationOffset": "0s"}
    if row is None:
        row = FirestoreFieldConfig(
            database=database,
            collection_group=group,
            field_path=path,
            body=kept,
            update_time=call.now,
        )
        call.session.add(row)
    else:
        row.body = kept
        row.update_time = call.now
    await call.session.flush()
    shown = _field_json(name, kept)
    return await _operation(call, database, "FieldOperationMetadata", shown)


async def sweep(session: AsyncSession, now: datetime) -> None:
    """Deletes the documents whose TTL field has passed, a batch per field and round. The text of a
    timestamp sorts as its time, since every stored timestamp has the same form."""
    rows = list(
        (
            await session.execute(
                select(FirestoreFieldConfig).where(
                    FirestoreFieldConfig.body["ttlConfig"]["state"].astext == "ACTIVE"
                )
            )
        ).scalars()
    )
    for row in rows:
        path = row.field_path.split(".")
        await session.execute(
            text(
                "DELETE FROM firestore_documents WHERE id IN (SELECT id FROM firestore_documents"
                " WHERE database = :database AND collection_id = :group"
                " AND (fields #> CAST(:path AS TEXT[])) -> 'timestampValue' IS NOT NULL"
                " AND (fields #> CAST(:path AS TEXT[])) ->> 'timestampValue' <= :now"
                " LIMIT :batch)"
            ),
            {
                "database": row.database,
                "group": row.collection_group,
                "path": path,
                "now": _time(now),
                "batch": SWEEP_BATCH,
            },
        )


ADMIN_INDEXES = {
    "CreateIndex": create_index,
    "GetIndex": get_index,
    "ListIndexes": list_indexes,
    "DeleteIndex": delete_index,
    "GetField": get_field,
    "ListFields": list_fields,
    "UpdateField": update_field,
}
