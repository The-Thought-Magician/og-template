"""Firestore documents: read, create, update, delete, batch reads and writes, commit and the write
stream.

A handler takes the JSON form of its request as a dict and returns the JSON form of its answer.
The gRPC server and the REST router both call these, so the two see the same answers.
"""

import copy
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.cloud.call import Call, Refused
from app.cloud.data import google_names as n
from app.cloud.data import google_txn as txn
from app.cloud.data import google_values as v
from app.cloud.data.google_filter import field_path, stored_at
from app.cloud.data.google_names import Scope
from app.cloud.data.google_transforms import apply_transforms, put_at
from app.cloud.data.tables_google import FirestoreDocument

DEFAULT_PAGE = 100
MAX_PAGE = 1000


def reject_past_reads(request: dict[str, Any]) -> None:
    """Reads at an earlier time need old versions, which this server does not keep."""
    if "readTime" in request:
        raise Refused(
            "FAILED_PRECONDITION",
            "Reads at an earlier time are not kept on this server. Read the current state.",
            400,
        )


def may_use(caller: Scope, database: str) -> None:
    n.allowed(caller.firestore_prefix, n.database_id(database))


async def row_of(session: AsyncSession, database: str, name: str) -> FirestoreDocument | None:
    return await session.scalar(
        select(FirestoreDocument).where(
            FirestoreDocument.database == database, FirestoreDocument.name == name
        )
    )


def doc_json(row: FirestoreDocument, mask: dict[str, Any] | None = None) -> dict[str, Any]:
    fields = row.fields if not mask else pick(row.fields, row.name, mask.get("fieldPaths", []))
    return {
        "name": row.name,
        "fields": fields,
        "createTime": v.time_text(row.create_time),
        "updateTime": v.time_text(row.update_time),
    }


def pick(fields: dict[str, Any], name: str, paths: list[str]) -> dict[str, Any]:
    """Only the fields named by the mask, nested paths included."""
    out: dict[str, Any] = {}
    for path in paths:
        segments = field_path(path)
        value = stored_at(fields, name, segments)
        if value is None:
            continue
        node = out
        for segment in segments[:-1]:
            child = node.setdefault(segment, {"mapValue": {"fields": {}}})
            node = child["mapValue"]["fields"]
        node[segments[-1]] = value
    return out


def _remove(fields: dict[str, Any], segments: list[str]) -> None:
    node = fields
    for segment in segments[:-1]:
        child = node.get(segment)
        if not isinstance(child, dict) or "mapValue" not in child:
            return
        node = child["mapValue"]["fields"]
    node.pop(segments[-1], None)


def merged(
    base: dict[str, Any], given: dict[str, Any], name: str, paths: list[str] | None
) -> dict[str, Any]:
    """The fields after a write. Without a mask the given fields replace all of them; with one,
    only the masked paths change, and a masked path the document lacks is removed."""
    if not paths:
        return copy.deepcopy(given)
    out = copy.deepcopy(base)
    for path in paths:
        segments = field_path(path)
        value = stored_at(given, name, segments)
        if value is None:
            _remove(out, segments)
        else:
            put_at(out, segments, copy.deepcopy(value))
    return out


def check_precondition(precondition: dict[str, Any] | None, row: FirestoreDocument | None) -> None:
    if not precondition:
        return
    if "exists" in precondition:
        if precondition["exists"] and row is None:
            raise Refused("NOT_FOUND", "No document to change: it does not exist.", 404)
        if not precondition["exists"] and row is not None:
            raise Refused("ALREADY_EXISTS", "The document already exists.", 409)
    if "updateTime" in precondition:
        wanted = v.micros_of(precondition["updateTime"])
        if row is None or row.update_time != wanted:
            raise Refused("FAILED_PRECONDITION", "The document changed since it was read.", 400)


async def stored_write(
    session: AsyncSession, database: str, name: str, fields: dict[str, Any], now: Any
) -> FirestoreDocument:
    """Inserts the document, or updates it and keeps its create time."""
    row = await row_of(session, database, name)
    v.check_size(name, fields)
    collection = name.rsplit("/", 1)[0]
    collection_id = collection.rsplit("/", 1)[1]
    if row is None:
        row = FirestoreDocument(
            database=database,
            name=name,
            collection=collection,
            collection_id=collection_id,
            fields=fields,
            create_time=now,
            update_time=now,
        )
        session.add(row)
    else:
        row.fields = fields
        row.update_time = now
    await session.flush()
    return row


async def apply_write(
    session: AsyncSession, database: str, write: dict[str, Any], now: Any
) -> dict[str, Any]:
    """Applies one write of a commit. The caller has locked the names and checked the caller."""
    if "update" in write:
        document = write["update"]
        name = document.get("name", "")
        n.check_document_name(name)
        given = v.stored_fields(document.get("fields", {}))
        row = await row_of(session, database, name)
        check_precondition(write.get("currentDocument"), row)
        base = row.fields if row is not None else {}
        paths = (write.get("updateMask") or {}).get("fieldPaths")
        fields = merged(base, given, name, paths)
        results = apply_transforms(fields, name, write.get("updateTransforms", []), now)
        row = await stored_write(session, database, name, fields, now)
        return {"updateTime": v.time_text(row.update_time), "transformResults": results}
    if "delete" in write:
        name = write["delete"]
        n.check_document_name(name)
        row = await row_of(session, database, name)
        check_precondition(write.get("currentDocument"), row)
        if row is not None:
            await session.delete(row)
            await session.flush()
        return {"updateTime": v.time_text(now)}
    if "transform" in write:
        body = write["transform"]
        name = body.get("document", "")
        n.check_document_name(name)
        row = await row_of(session, database, name)
        if row is None:
            raise Refused("NOT_FOUND", "The document to transform does not exist.", 404)
        fields = copy.deepcopy(row.fields)
        results = apply_transforms(fields, name, body.get("fieldTransforms", []), now)
        row = await stored_write(session, database, name, fields, now)
        return {"updateTime": v.time_text(row.update_time), "transformResults": results}
    raise n.bad("A write is an update, a delete or a transform.")


def _names_of(writes: list[dict[str, Any]]) -> list[str]:
    names: list[str] = []
    for write in writes:
        for key in ("update", "transform"):
            if key in write:
                body = write[key]
                names.append(body.get("name") or body.get("document") or "")
        if "delete" in write:
            names.append(write["delete"])
    return [name for name in names if name]


async def _read_transaction(call: Call, database: str, request: dict[str, Any]) -> Any:
    token = request.get("transaction")
    if not token:
        return None
    return await txn.use(call, database, token)


async def get_document(call: Call, caller: Scope, request: dict[str, Any]) -> dict[str, Any]:
    name = request.get("name", "")
    database, _ = n.check_document_name(name)
    may_use(caller, database)
    reject_past_reads(request)
    open_txn = await _read_transaction(call, database, request)
    row = await row_of(call.session, database, name)
    await txn.remember(call.session, open_txn, [(name, row.update_time if row else None)])
    if row is None:
        raise n.missing(f"Document {name} is not found.")
    return doc_json(row, request.get("mask"))


async def list_documents(call: Call, caller: Scope, request: dict[str, Any]) -> dict[str, Any]:
    parent, collection_id = request.get("parent", ""), request.get("collectionId", "")
    database = n.database_of(parent)
    may_use(caller, database)
    reject_past_reads(request)
    if request.get("orderBy") or request.get("showMissing"):
        raise Refused(
            "UNIMPLEMENTED",
            "Ordering the list and showing missing documents are not built on this server.",
            501,
        )
    collection = _collection(parent, collection_id)
    size = min(max(int(request.get("pageSize") or DEFAULT_PAGE), 1), MAX_PAGE)
    after = _after(request.get("pageToken"), database)
    open_txn = await _read_transaction(call, database, request)
    stmt = (
        select(FirestoreDocument)
        .where(FirestoreDocument.database == database, FirestoreDocument.collection == collection)
        .order_by(FirestoreDocument.name)
        .limit(size + 1)
    )
    if after is not None:
        stmt = stmt.where(FirestoreDocument.name > after)
    rows = list((await call.session.execute(stmt)).scalars().all())
    more = len(rows) > size
    rows = rows[:size]
    await txn.remember(call.session, open_txn, [(r.name, r.update_time) for r in rows])
    token = _token(rows[-1].name) if more and rows else ""
    return {
        "documents": [doc_json(row, request.get("mask")) for row in rows],
        "nextPageToken": token,
    }


def _collection(parent: str, collection_id: str) -> str:
    # The route takes the last segment of the path, which has no slash.
    if not collection_id:
        raise n.bad("A collection ID is one name.")
    if not parent.endswith("/documents"):
        n.check_document_name(parent)
    return f"{parent}/{collection_id}"


def _token(name: str) -> str:
    return v.b64_text(name.encode())


def _after(token: Any, database: str) -> str | None:
    if not token:
        return None
    try:
        name = v.b64(token).decode()
    except UnicodeDecodeError:
        raise n.bad("A page token is not valid.") from None
    if not name.startswith(database):
        raise n.bad("A page token is not valid.")
    return name


async def create_document(call: Call, caller: Scope, request: dict[str, Any]) -> dict[str, Any]:
    parent = request.get("parent", "")
    database = n.database_of(parent)
    may_use(caller, database)
    collection = _collection(parent, request.get("collectionId", ""))
    doc_id = request.get("documentId") or n.auto_id()
    n.check_doc_id(doc_id)
    name = f"{collection}/{doc_id}"
    n.check_document_name(name)
    fields = v.stored_fields((request.get("document") or {}).get("fields", {}))
    await txn.lock_names(call.session, database, [name])
    if await row_of(call.session, database, name) is not None:
        raise Refused("ALREADY_EXISTS", "The document already exists.", 409)
    row = await stored_write(call.session, database, name, fields, call.now)
    return doc_json(row, request.get("mask"))


async def update_document(call: Call, caller: Scope, request: dict[str, Any]) -> dict[str, Any]:
    document = request.get("document") or {}
    name = document.get("name", "")
    database, _ = n.check_document_name(name)
    may_use(caller, database)
    write = {
        "update": document,
        "updateMask": request.get("updateMask"),
        "currentDocument": request.get("currentDocument"),
    }
    await txn.lock_names(call.session, database, [name])
    await apply_write(call.session, database, write, call.now)
    row = await row_of(call.session, database, name)
    return doc_json(row, request.get("mask")) if row else {}


async def delete_document(call: Call, caller: Scope, request: dict[str, Any]) -> dict[str, Any]:
    name = request.get("name", "")
    database, _ = n.check_document_name(name)
    may_use(caller, database)
    await txn.lock_names(call.session, database, [name])
    await apply_write(
        call.session,
        database,
        {"delete": name, "currentDocument": request.get("currentDocument")},
        call.now,
    )
    return {}


async def batch_get(call: Call, caller: Scope, request: dict[str, Any]) -> list[dict[str, Any]]:
    """A stream of answers, one per name, in the order of the names. A new transaction is named
    in the first answer."""
    database = n.database_of(request.get("database", ""))
    may_use(caller, database)
    reject_past_reads(request)
    token: str | None = None
    open_txn = None
    if request.get("newTransaction") is not None:
        read_only = "readOnly" in request["newTransaction"]
        token = (await txn.begin(call, database, read_only))["transaction"]
        if not read_only:
            open_txn = await txn.use(call, database, token)
    elif request.get("transaction"):
        open_txn = await txn.use(call, database, request["transaction"])
        token = request["transaction"]
    out: list[dict[str, Any]] = []
    now = v.time_text(call.now)
    for name in request.get("documents", []):
        found_db, _ = n.check_document_name(name)
        if found_db != database:
            raise n.bad("Every name of a batch read is in the same database.")
        row = await row_of(call.session, database, name)
        await txn.remember(call.session, open_txn, [(name, row.update_time if row else None)])
        item: dict[str, Any] = (
            {"found": doc_json(row, request.get("mask"))} if row else {"missing": name}
        )
        item["readTime"] = now
        out.append(item)
    if token is not None:
        if out:
            out[0]["transaction"] = token
        else:
            out.append({"transaction": token, "readTime": now})
    return out


async def batch_write(call: Call, caller: Scope, request: dict[str, Any]) -> dict[str, Any]:
    """Writes that are not atomic: each write lands or fails alone, in a savepoint."""
    database = n.database_of(request.get("database", ""))
    may_use(caller, database)
    writes = request.get("writes", [])
    await txn.lock_names(call.session, database, _names_of(writes))
    results: list[dict[str, Any]] = []
    statuses: list[dict[str, Any]] = []
    for write in writes:
        try:
            async with call.session.begin_nested():
                result = await apply_write(call.session, database, write, call.now)
            results.append(result)
            statuses.append({"code": 0})
        except Refused as refused:
            results.append({})
            statuses.append({"code": n.GRPC_CODE.get(refused.code, 2), "message": refused.message})
    return {"writeResults": results, "status": statuses}


async def commit(call: Call, caller: Scope, request: dict[str, Any]) -> dict[str, Any]:
    """Applies all the writes or none, after the transaction's reads are still current."""
    database = n.database_of(request.get("database", ""))
    may_use(caller, database)
    writes = request.get("writes", [])
    open_txn = await _read_transaction(call, database, request)
    await txn.lock_names(call.session, database, _names_of(writes))
    if open_txn is not None:
        if open_txn.read_only and writes:
            raise Refused("INVALID_ARGUMENT", "A read-only transaction cannot write.", 400)
        await txn.check_reads(call.session, open_txn)
    results = [await apply_write(call.session, database, w, call.now) for w in writes]
    if open_txn is not None:
        await txn.finish(call.session, open_txn)
    return {"writeResults": results, "commitTime": v.time_text(call.now)}


async def rollback(call: Call, caller: Scope, request: dict[str, Any]) -> dict[str, Any]:
    database = n.database_of(request.get("database", ""))
    may_use(caller, database)
    open_txn = await _read_transaction(call, database, request)
    if open_txn is None:
        raise n.bad("A rollback names the transaction to end.")
    await txn.finish(call.session, open_txn)
    return {}


async def begin_transaction(call: Call, caller: Scope, request: dict[str, Any]) -> dict[str, Any]:
    database = n.database_of(request.get("database", ""))
    may_use(caller, database)
    options = request.get("options") or {}
    if "readOnly" in options:
        reject_past_reads(options["readOnly"])
    return await txn.begin(call, database, read_only="readOnly" in options)
