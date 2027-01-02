"""Documents of a Cosmos container: create, upsert, read, replace, patch, delete, read feed,
change feed, queries and transactional batches.

Every write needs the container's row locked, which the caller does when it opens the scope. That
makes parallel writers of one container run in turn, and it gives each write the next change
number (`lsn`), which the change feed reads in order. A document whose TTL has passed is treated
as gone. Its ETag changes with every write, and an If-Match that names an older one gets 412.
"""

import base64
import json
import uuid
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from sqlalchemy import and_, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.cloud.data import azure_cosmos_eval as evaluate
from app.cloud.data import azure_cosmos_sql as sql
from app.cloud.data import azure_cosmos_unique as unique
from app.cloud.data.azure_cosmos_patch import _apply, protected_of
from app.cloud.data.azure_errors import Failure, cosmos
from app.cloud.data.tables_azure import AzureContainer, AzureItem

ID_LIMIT = 255
PAGE_DEFAULT = 100
PAGE_MAX = 1000
SCAN_CHUNK = 500


@dataclass
class Scope:
    session: AsyncSession
    account: str
    database: str
    # Locked for writes, so that the change numbers of the container are given in turn.
    container: AzureContainer
    now: datetime
    item_bytes: int
    scan_rows: int
    seconds: float
    sql_bytes: int


@dataclass(frozen=True)
class Result:
    status: int
    body: Any
    etag: str | None = None
    lsn: int | None = None
    token: str | None = None


def _refuse(message: str, code: str = "BadRequest", status: int = 400) -> Failure:
    return cosmos(code, message, status)


def canonical(values: list[Any]) -> str:
    return json.dumps(values, sort_keys=True, separators=(",", ":"))


def _navigate(doc: dict[str, Any], path: str) -> Any:
    value: Any = doc
    for step in [part for part in path.split("/") if part]:
        if not isinstance(value, dict) or step not in value:
            return evaluate.UNDEFINED
        value = value[step]
    return value


def key_of(doc: dict[str, Any], paths: list[str]) -> str:
    """The partition key of a document as the SDK's header writes it; a missing value is {}."""
    values = []
    for path in paths:
        value = _navigate(doc, path)
        values.append({} if value is evaluate.UNDEFINED else value)
    return canonical(values)


def header_key(text: str, count: int = 1) -> str:
    """The partition key header, read and written back in canonical form: one value per key path."""
    try:
        value = json.loads(text)
    except ValueError:
        raise _refuse("The partition key header is not JSON.") from None
    if not isinstance(value, list) or len(value) != count:
        raise _refuse(
            f"The partition key header is a JSON array of {count} value(s), one for each path."
        )
    return canonical(value)


def _live(row: AzureItem, container: AzureContainer, now: datetime) -> bool:
    doc = row.doc
    ttl = doc.get("ttl", container.default_ttl)
    if not isinstance(ttl, int) or ttl == -1:
        return True
    return int(now.timestamp()) <= int(doc.get("_ts", 0)) + ttl


async def _raw(scope: Scope, item_id: str, key: str, lock: bool) -> AzureItem | None:
    ident = (scope.account, scope.database, scope.container.id, key, item_id)
    return await scope.session.get(AzureItem, ident, with_for_update=lock)


async def _live_row(scope: Scope, item_id: str, key: str, lock: bool) -> AzureItem:
    row = await _raw(scope, item_id, key, lock)
    if row is None or not _live(row, scope.container, scope.now):
        raise _refuse("Resource Not Found.", "NotFound", 404)
    return row


def _document(body: object) -> dict[str, Any]:
    if not isinstance(body, dict):
        raise _refuse("The document is not a JSON object.")
    return body


def _check_id(doc: Any) -> str:
    if not isinstance(doc, dict):
        raise _refuse("The document is not a JSON object.")
    item_id = doc.get("id")
    if not isinstance(item_id, str) or not item_id or len(item_id) > ID_LIMIT:
        raise _refuse("A document needs an id of text, at most 255 characters.")
    return item_id


def _size(scope: Scope, doc: dict[str, Any]) -> None:
    if len(json.dumps(doc).encode()) > scope.item_bytes:
        raise _refuse(
            "The document is larger than the server allows.", "RequestEntityTooLarge", 413
        )


def _match(row: AzureItem, if_match: str | None) -> None:
    if if_match is not None and if_match not in ("*", row.doc["_etag"]):
        raise _refuse(
            "The operation specified an eTag that is different from the version available.",
            "PreconditionFailed",
            412,
        )


async def _write(scope: Scope, doc: dict[str, Any], old: AzureItem | None, key: str) -> Result:
    container = scope.container
    # An expired document is no document: writing over its row is a create, and gets a 201.
    created = old is None or not _live(old, container, scope.now)
    container.lsn += 1
    lsn = container.lsn
    rid = (
        old.doc["_rid"]
        if old is not None
        else base64.urlsafe_b64encode(uuid.uuid4().bytes[:12]).decode()
    )
    item_id = doc["id"]
    stored = doc | {
        "_rid": rid,
        "_self": f"dbs/{scope.database}/colls/{container.id}/docs/{item_id}/",
        "_etag": f'"{uuid.uuid4()}"',
        "_ts": int(scope.now.timestamp()),
        "_attachments": "attachments/",
        "_lsn": lsn,
    }
    await unique.store(scope.session, container, stored, item_id, key, scope.now, _live)
    if old is None:
        scope.session.add(
            AzureItem(
                account=scope.account,
                database=scope.database,
                container=container.id,
                id=item_id,
                pk=key,
                doc=stored,
                lsn=lsn,
            )
        )
    else:
        old.doc, old.pk, old.lsn = stored, key, lsn
    await scope.session.flush()
    return Result(201 if created else 200, stored, stored["_etag"], lsn)


async def create(scope: Scope, doc: dict[str, Any], key: str, upsert: bool) -> Result:
    item_id = _check_id(doc)
    _size(scope, doc)
    old = await _raw(scope, item_id, key, lock=True)
    if old is not None and _live(old, scope.container, scope.now) and not upsert:
        raise _refuse("Resource with specified id or name already exists.", "Conflict", 409)
    # A new document, an upsert, or an expired document whose row is reused.
    return await _write(scope, doc, old, key)


async def replace(
    scope: Scope, item_id: str, doc: dict[str, Any], key: str, if_match: str | None
) -> Result:
    if _check_id(doc) != item_id:
        raise _refuse("The id in the body does not match the id in the address.")
    _size(scope, doc)
    old = await _live_row(scope, item_id, key, lock=True)
    _match(old, if_match)
    return await _write(scope, doc, old, key)


async def read(scope: Scope, item_id: str, key: str, if_none_match: str | None) -> Result:
    row = await _live_row(scope, item_id, key, lock=False)
    etag = row.doc["_etag"]
    if if_none_match is not None and if_none_match == etag:
        return Result(304, None, etag)
    return Result(200, row.doc, etag)


async def delete(scope: Scope, item_id: str, key: str, if_match: str | None) -> Result:
    row = await _live_row(scope, item_id, key, lock=True)
    _match(row, if_match)
    await unique.forget(scope.session, scope.container, item_id, key)
    await scope.session.delete(row)
    await scope.session.flush()
    return Result(204, None)


def _condition(text: str, sql_bytes: int) -> tuple[sql.Expr, str]:
    """A patch condition: a bare predicate, or a FROM and WHERE like a query's."""
    if text.lstrip().lower().startswith("from "):
        parsed = sql.parse_query("SELECT * " + text.strip(), sql_bytes)
        if parsed.where is None:
            raise _refuse("A patch condition needs a WHERE.")
        return parsed.where, parsed.alias
    return sql.parse_condition(text, sql_bytes), "c"


async def patch(
    scope: Scope, item_id: str, key: str, body: dict[str, Any], if_match: str | None
) -> Result:
    operations = body.get("operations")
    if not isinstance(operations, list) or not operations:
        raise _refuse("A patch needs a list of operations.")
    row = await _live_row(scope, item_id, key, lock=True)
    _match(row, if_match)
    doc = json.loads(json.dumps(row.doc))
    condition = body.get("condition")
    if isinstance(condition, str) and condition.strip():
        expr, alias = _condition(condition, scope.sql_bytes)
        if not evaluate.condition_holds(expr, alias, doc, {}):
            raise _refuse("The patch condition is not met.", "PreconditionFailed", 412)
    protected = protected_of(scope.container.paths)
    for op in operations:
        if not isinstance(op, dict):
            raise _refuse("A patch operation is an object.")
        _apply(doc, op, protected)
    doc["id"] = item_id
    _size(scope, doc)
    return await _write(scope, doc, row, key)


def page_size(text: str | None) -> int:
    try:
        value = int(text) if text is not None else PAGE_DEFAULT
    except ValueError:
        raise _refuse("x-ms-max-item-count is not a whole number.") from None
    if value < 0:
        return PAGE_DEFAULT
    return min(value, PAGE_MAX) or PAGE_DEFAULT


def _token_encode(data: dict[str, Any]) -> str:
    return base64.urlsafe_b64encode(json.dumps(data, sort_keys=True).encode()).decode()


def _resume(cursor: tuple[str, str] | None, skip: int) -> dict[str, Any]:
    """The token of a query window: where its rows start, and how many results to skip."""
    base = {"skip": skip}
    if cursor is not None:
        base |= {"pk": cursor[0], "id": cursor[1]}
    return base


def _token_decode(text: str | None) -> dict[str, Any]:
    if not text:
        return {}
    try:
        value = json.loads(base64.urlsafe_b64decode(text + "=" * (-len(text) % 4)))
    except ValueError:
        raise _refuse("The continuation token is not one the server gave out.") from None
    if not isinstance(value, dict):
        raise _refuse("The continuation token is not one the server gave out.")
    return value


def _cursor(token: dict[str, Any]) -> tuple[str, str] | None:
    pk, item_id = token.get("pk"), token.get("id")
    return (pk, item_id) if isinstance(pk, str) and isinstance(item_id, str) else None


def _token_of(row: AzureItem) -> str:
    return _token_encode({"pk": row.pk, "id": row.id})


async def _raw_after(scope: Scope, after: tuple[str, str] | None, limit: int) -> list[AzureItem]:
    """The stored rows after a (partition key, id) pair, in that order, expired ones included."""
    stmt = select(AzureItem).where(
        AzureItem.account == scope.account,
        AzureItem.database == scope.database,
        AzureItem.container == scope.container.id,
    )
    if after is not None:
        stmt = stmt.where(
            or_(
                AzureItem.pk > after[0],
                and_(AzureItem.pk == after[0], AzureItem.id > after[1]),
            )
        )
    ordered = stmt.order_by(AzureItem.pk, AzureItem.id).limit(limit)
    return list((await scope.session.scalars(ordered)).all())


async def read_feed(scope: Scope, max_items: str | None, continuation: str | None) -> Result:
    """All documents of the container, by id, a page at a time. Rows read per call are capped at
    scan_rows, expired ones included; past the cap the token carries on from the last row read."""
    size = page_size(max_items)
    last = _cursor(_token_decode(continuation))
    live: list[AzureItem] = []
    scanned = 0
    more = False
    while True:
        chunk = await _raw_after(scope, last, SCAN_CHUNK)
        if not chunk:
            break
        scanned += len(chunk)
        live += [row for row in chunk if _live(row, scope.container, scope.now)]
        last = (chunk[-1].pk, chunk[-1].id)
        if len(live) > size:
            more = True
            break
        if len(chunk) < SCAN_CHUNK:
            break
        if scanned >= scope.scan_rows:
            more = True
            break
    page = live[:size]
    body = {
        "_rid": scope.container.rid,
        "Documents": [row.doc for row in page],
        "_count": len(page),
    }
    if len(live) > size:
        token: str | None = _token_of(page[-1])
    elif more and last is not None:
        token = _token_encode({"pk": last[0], "id": last[1]})
    else:
        token = None
    return Result(200, body, token=token)


async def change_feed(
    scope: Scope, max_items: str | None, continuation: str | None, if_none: str | None
) -> Result:
    """The documents written after a change number, in the order they were written."""
    cursor_text = continuation or if_none or "0"
    if not cursor_text.isdigit():
        raise _refuse("The change feed continuation is not a number.")
    cursor = int(cursor_text)
    stmt = (
        select(AzureItem)
        .where(
            AzureItem.account == scope.account,
            AzureItem.database == scope.database,
            AzureItem.container == scope.container.id,
            AzureItem.lsn > cursor,
        )
        .order_by(AzureItem.lsn)
        .limit(page_size(max_items))
    )
    scanned = list((await scope.session.scalars(stmt)).all())
    if not scanned:
        return Result(304, None, str(cursor), cursor)
    # Expired rows count as read: the change number moves past them, so the feed never stalls on
    # them.
    newest = max(row.lsn for row in scanned)
    rows = [row for row in scanned if _live(row, scope.container, scope.now)]
    if not rows:
        return Result(304, None, str(newest), newest)
    body = {
        "_rid": scope.container.rid,
        "Documents": [row.doc for row in rows],
        "_count": len(rows),
    }
    return Result(200, body, str(newest), newest)


async def query(
    scope: Scope, text: str, params: list[Any], max_items: str | None, continuation: str | None
) -> Result:
    """A SELECT over the container. Rows are read in id order, a window at a time."""
    parsed = sql.parse_query(text, scope.sql_bytes)
    values = {
        str(item["name"]).lstrip("@"): item.get("value")
        for item in params
        if isinstance(item, dict) and isinstance(item.get("name"), str)
    }
    token = _token_decode(continuation)
    after = _cursor(token)
    skip = token.get("skip", 0) if isinstance(token.get("skip", 0), int) else 0
    window: list[AzureItem] = []
    last = after
    complete = True
    scanned = 0
    while True:
        chunk = await _raw_after(scope, last, SCAN_CHUNK)
        if not chunk:
            break
        scanned += len(chunk)
        window += [row for row in chunk if _live(row, scope.container, scope.now)]
        last = (chunk[-1].pk, chunk[-1].id)
        if scanned >= scope.scan_rows:
            complete = False
            break
        if len(chunk) < SCAN_CHUNK:
            break
    # A sort, a group or a total over part of the container would be a wrong answer, so it is
    # refused.
    if not complete and (parsed.order or parsed.group or parsed.aggregate):
        raise _refuse(
            "An ORDER BY, GROUP BY or aggregate over more items than one call reads "
            "is not built on this server."
        )
    results = evaluate.run(parsed, (row.doc for row in window), values, scope.seconds)
    size = page_size(max_items)
    if parsed.aggregate or parsed.group:
        size = max(size, len(results))
    shown = results[skip : skip + size]
    if skip + size < len(results):
        next_token: str | None = _token_encode(_resume(after, skip + size))
    elif not complete and last is not None:
        next_token = _token_encode(_resume(last, 0))
    else:
        next_token = None
    body = {"_rid": scope.container.rid, "Documents": shown, "_count": len(shown)}
    return Result(200, body, token=next_token)


async def batch(scope: Scope, operations: Any, atomic: bool) -> list[dict[str, Any]]:
    """Runs the operations in one savepoint. When `atomic`, one failure undoes them all."""
    if not isinstance(operations, list) or not operations or len(operations) > 100:
        raise _refuse("A batch holds from 1 to 100 operations.")
    replies: list[dict[str, Any]] = []
    failed_at: int | None = None
    async with scope.session.begin_nested() as savepoint:
        for index, op in enumerate(operations):
            try:
                replies.append(await _one_batch(scope, op))
            except Failure as refused:
                replies.append(
                    {
                        "statusCode": refused.status,
                        "resourceBody": {"code": refused.code, "message": refused.message},
                    }
                )
                if failed_at is None:
                    failed_at = index
                if atomic:
                    break
        if failed_at is not None and atomic:
            await savepoint.rollback()
    if failed_at is None or not atomic:
        return replies
    return [
        replies[index]
        if index == failed_at
        else {
            "statusCode": 424,
            "resourceBody": {"code": "FailedDependency", "message": "Another operation failed."},
        }
        for index in range(len(operations))
    ]


async def _one_batch(scope: Scope, op: Any) -> dict[str, Any]:
    if not isinstance(op, dict):
        raise _refuse("A batch operation is an object.")
    kind = op.get("operationType")
    body = op.get("resourceBody")
    if "partitionKey" in op:
        key = header_key(json.dumps(op["partitionKey"]), len(scope.container.paths))
    else:
        key = key_of(body if isinstance(body, dict) else {}, scope.container.paths)
    if kind in ("Create", "Upsert"):
        result = await create(scope, _document(body), key, upsert=kind == "Upsert")
    elif kind == "Replace":
        result = await replace(scope, _check_id(body), _document(body), key, op.get("ifMatch"))
    elif kind == "Read":
        result = await read(scope, str(op.get("id", "")), key, None)
    elif kind == "Delete":
        result = await delete(scope, str(op.get("id", "")), key, op.get("ifMatch"))
    elif kind == "Patch":
        result = await patch(scope, str(op.get("id", "")), key, body or {}, op.get("ifMatch"))
    else:
        raise _refuse("A batch operation type is Create, Upsert, Read, Replace, Delete or Patch.")
    return {"statusCode": result.status, "resourceBody": result.body, "etag": result.etag}
