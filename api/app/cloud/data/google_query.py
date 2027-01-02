"""Firestore queries: RunQuery, RunAggregationQuery, PartitionQuery and ListCollectionIds.

A query reads the documents of its collection (or of all its sub-collections), checks the filters
in Python, then sorts, applies the cursors, the offset, the limit and the projection. Reads are
capped by the scan limit and the time limit of the settings, so one call cannot read a whole
database. Nearest-vector search is a plain scan too.
"""

import math
from typing import Any

from sqlalchemy import select, text

from app.cloud.call import Call, Refused
from app.cloud.data import google_names as n
from app.cloud.data import google_txn as txn
from app.cloud.data import google_values as v
from app.cloud.data.google_documents import (
    doc_json,
    may_use,
    pick,
    reject_past_reads,
)
from app.cloud.data.google_filter import field_path, matches, stored_at
from app.cloud.data.google_names import Scope
from app.cloud.data.settings_google import load as load_settings
from app.cloud.data.tables_google import FirestoreDocument

NAME_ORDER = [(["__name__"], False)]
DEFAULT_PAGE = 100
MAX_PAGE = 1000
DISTANCES = ("EUCLIDEAN", "COSINE", "DOT_PRODUCT")


def bad(message: str) -> Refused:
    return Refused("INVALID_ARGUMENT", message, 400)


async def _limits(call: Call) -> None:
    """Sets the statement time limit from the settings. The value is a number from our own
    settings, never from a client."""
    ms = int(load_settings().google_data_time_limit * 1000)
    await call.session.execute(text(f"SET LOCAL statement_timeout = {ms}"))


def _selector(query: dict[str, Any], parent: str) -> tuple[str, str, bool]:
    """The collection ID, the collection path it names under `parent`, and whether all its
    descendants count."""
    selectors = query.get("from", [])
    if len(selectors) != 1:
        raise Refused("UNIMPLEMENTED", "A query reads exactly one collection on this server.", 501)
    collection_id = selectors[0].get("collectionId", "")
    if not collection_id or "/" in collection_id:
        raise bad("A collection ID is one name, without a slash.")
    descendants = bool(selectors[0].get("allDescendants"))
    return collection_id, f"{parent}/{collection_id}", descendants


async def _candidates(
    call: Call, database: str, parent: str, collection_id: str, descendants: bool
) -> list[FirestoreDocument]:
    """The documents the query may return, by name, at most the scan limit of them."""
    await _limits(call)
    stmt = select(FirestoreDocument).where(FirestoreDocument.database == database)
    if descendants:
        stmt = stmt.where(
            FirestoreDocument.collection_id == collection_id,
            FirestoreDocument.name.startswith(f"{parent}/", autoescape=True),
        )
    else:
        stmt = stmt.where(FirestoreDocument.collection == f"{parent}/{collection_id}")
    stmt = stmt.order_by(FirestoreDocument.name).limit(load_settings().google_data_scan_limit + 1)
    rows = list((await call.session.execute(stmt)).scalars().all())
    if len(rows) > load_settings().google_data_scan_limit:
        raise Refused(
            "RESOURCE_EXHAUSTED",
            "The query reads more documents than this server allows in one call. Narrow it.",
            429,
        )
    return rows


def _orders(query: dict[str, Any]) -> list[tuple[list[str], bool]]:
    orders = [
        (field_path(item.get("field", {}).get("fieldPath")), item.get("direction") == "DESCENDING")
        for item in query.get("orderBy", [])
    ]
    orders = orders or list(NAME_ORDER)
    if not any(path == ["__name__"] for path, _ in orders):
        orders.append((["__name__"], False))
    return orders


def _key(row: FirestoreDocument, path: list[str]) -> tuple[Any, ...] | None:
    value = stored_at(row.fields, row.name, path)
    if value is None:
        return None
    return v.sort_key(value)


def _ordered(rows: list[FirestoreDocument], orders: list[tuple[list[str], bool]]) -> list:
    """Keeps the documents that have every ordered field, sorted. Sorting runs from the last
    field to the first, so that a stable sort gives the full order."""
    kept = []
    for row in rows:
        if all(_key(row, path) is not None for path, _ in orders if path != ["__name__"]):
            kept.append(row)
    for path, descending in reversed(orders):
        kept.sort(key=lambda row: _key(row, path) or (), reverse=descending)
    return kept


def _cursor_cmp(row: FirestoreDocument, orders: list, cursor: dict[str, Any]) -> int:
    """-1, 0 or 1: where the row sits against the cursor, in the query's order. A cursor may name
    a prefix of the ordered fields; the fields it does not name leave the row level with it."""
    values = cursor.get("values", [])
    if len(values) > len(orders):
        raise bad("A cursor has at most one value for each ordered field.")
    for (path, descending), given in zip(orders, values, strict=False):
        left = _key(row, path) or ()
        right = v.sort_key(v.stored(given))
        step = (left > right) - (left < right)
        if step:
            return -step if descending else step
    return 0


def _within(row: FirestoreDocument, orders: list, query: dict[str, Any]) -> bool:
    start, end = query.get("startAt"), query.get("endAt")
    if start is not None:
        cmp = _cursor_cmp(row, orders, start)
        if cmp < 0 or (cmp == 0 and not start.get("before")):
            return False
    if end is not None:
        cmp = _cursor_cmp(row, orders, end)
        if cmp > 0 or (cmp == 0 and end.get("before")):
            return False
    return True


def _distance(measure: str, query_vector: list[float], doc: list[float]) -> float:
    dot = sum(a * b for a, b in zip(query_vector, doc, strict=True))
    if measure == "EUCLIDEAN":
        return math.sqrt(sum((a - b) ** 2 for a, b in zip(query_vector, doc, strict=True)))
    if measure == "COSINE":
        norms = math.sqrt(sum(a * a for a in query_vector) * sum(b * b for b in doc))
        return 1.0 if norms == 0 else 1.0 - dot / norms
    return -dot


def _numbers(stored_value: dict[str, Any] | None) -> list[float] | None:
    if stored_value is None or "arrayValue" not in stored_value:
        return None
    out = [v.number_of(item) for item in stored_value["arrayValue"].get("values", [])]
    return None if any(x is None for x in out) else [float(x) for x in out]  # type: ignore[arg-type]


def _nearest(rows: list, query: dict[str, Any]) -> list[tuple[FirestoreDocument, float]]:
    """The documents nearest to the query vector, by the chosen measure, within the threshold."""
    near = query["findNearest"]
    path = field_path(near.get("vectorField", {}).get("fieldPath"))
    measure = near.get("distanceMeasure", "EUCLIDEAN")
    if measure not in DISTANCES:
        raise bad("The distance measure is EUCLIDEAN, COSINE or DOT_PRODUCT.")
    target = _numbers(v.stored(near.get("queryVector") or {}))
    if not target:
        raise bad("A nearest query needs a query vector of numbers.")
    threshold = near.get("distanceThreshold")
    scored = []
    for row in rows:
        vector = _numbers(stored_at(row.fields, row.name, path))
        if vector is None or len(vector) != len(target):
            continue
        distance = _distance(measure, target, vector)
        if threshold is not None:
            # DOT_PRODUCT keeps the documents at or above the threshold, as its distance is the
            # negated dot product; the other measures keep those at or below it.
            if measure == "DOT_PRODUCT":
                if -distance < float(threshold):
                    continue
            elif distance > float(threshold):
                continue
        scored.append((row, distance))
    scored.sort(key=lambda pair: (pair[1], pair[0].name))
    limit = near.get("limit")
    return scored[: int(limit)] if limit is not None else scored


def _project(query: dict[str, Any], row: FirestoreDocument) -> dict[str, Any]:
    select_fields = (query.get("select") or {}).get("fields")
    if select_fields is None:
        return doc_json(row)
    paths = [item.get("fieldPath", "") for item in select_fields]
    out = doc_json(row)
    out["fields"] = pick(row.fields, row.name, paths)
    return out


async def _matching(
    call: Call, database: str, parent: str, query: dict[str, Any]
) -> list[FirestoreDocument]:
    """The documents of a query after the filters, the order, the cursors, the offset and the
    limit. A nearest query gives its documents by distance instead."""
    collection_id, _, descendants = _selector(query, parent)
    rows = await _candidates(call, database, parent, collection_id, descendants)
    tree = query.get("where")
    if tree:
        rows = [row for row in rows if matches(tree, row.fields, row.name)]
    if "findNearest" in query:
        return [row for row, _ in _nearest(rows, query)]
    orders = _orders(query)
    rows = _ordered(rows, orders)
    rows = [row for row in rows if _within(row, orders, query)]
    offset = int(query.get("offset") or 0)
    rows = rows[offset:]
    limit = query.get("limit")
    if limit is not None:
        rows = rows[: int(limit)]
    return rows


async def run_query(call: Call, caller: Scope, request: dict[str, Any]) -> list[dict[str, Any]]:
    """A stream: one answer per document, then one with the read time only when none matched."""
    database = n.database_of(request.get("parent", ""))
    may_use(caller, database)
    reject_past_reads(request)
    query = request.get("structuredQuery") or {}
    open_txn = None
    token = None
    if request.get("newTransaction") is not None:
        read_only = "readOnly" in request["newTransaction"]
        token = (await txn.begin(call, database, read_only))["transaction"]
        if not read_only:
            open_txn = await txn.use(call, database, token)
    elif request.get("transaction"):
        open_txn = await txn.use(call, database, request["transaction"])
        token = request["transaction"]
    rows = await _matching(call, database, request.get("parent", ""), query)
    await txn.remember(call.session, open_txn, [(r.name, r.update_time) for r in rows])
    now = v.time_text(call.now)
    out: list[dict[str, Any]] = []
    for row in rows:
        out.append({"document": _project(query, row), "readTime": now})
    if not out:
        out.append({"readTime": now})
    if token is not None:
        out[0]["transaction"] = token
    return out


async def run_aggregation(
    call: Call, caller: Scope, request: dict[str, Any]
) -> list[dict[str, Any]]:
    database = n.database_of(request.get("parent", ""))
    may_use(caller, database)
    reject_past_reads(request)
    aggregation = request.get("structuredAggregationQuery") or {}
    query = aggregation.get("structuredQuery") or {}
    rows = await _matching(call, database, request.get("parent", ""), query)
    fields: dict[str, Any] = {}
    for item in aggregation.get("aggregations", []):
        fields[item.get("alias", "")] = _aggregate(item, rows)
    return [{"result": {"aggregateFields": fields}, "readTime": v.time_text(call.now)}]


def _aggregate(item: dict[str, Any], rows: list[FirestoreDocument]) -> dict[str, Any]:
    if "count" in item:
        count = len(rows)
        up_to = int((item["count"] or {}).get("upTo") or 0)
        if up_to:
            count = min(count, up_to)
        return {"integerValue": str(count)}
    path = field_path(
        item.get("sum" if "sum" in item else "avg", {}).get("field", {}).get("fieldPath")
    )
    numbers = []
    all_ints = True
    for row in rows:
        value = stored_at(row.fields, row.name, path)
        number = v.number_of(value) if value else None
        if number is None:
            continue
        numbers.append(number)
        all_ints = all_ints and "integerValue" in (value or {})
    if "sum" in item:
        if all_ints:
            return {"integerValue": str(int(sum(numbers)))}
        return {"doubleValue": float(sum(numbers))}
    if not numbers:
        return {"nullValue": None}
    return {"doubleValue": sum(numbers) / len(numbers)}


async def partition_query(call: Call, caller: Scope, request: dict[str, Any]) -> dict[str, Any]:
    """Cursors that split the documents of a collection group into parts, by name."""
    database = n.database_of(request.get("parent", ""))
    may_use(caller, database)
    query = request.get("structuredQuery") or {}
    collection_id, _, descendants = _selector(query, request.get("parent", ""))
    if not descendants:
        raise bad("A partition query reads all the descendants of a collection group.")
    count = int(request.get("partitionCount") or 1)
    if count < 1:
        raise bad("A partition count is at least 1.")
    rows = await _candidates(call, database, request.get("parent", ""), collection_id, True)
    names = [row.name for row in rows]
    cuts = sorted({index * len(names) // count for index in range(1, count)} - {0})
    partitions = [
        {"values": [{"referenceValue": names[cut]}], "before": True}
        for cut in cuts
        if cut < len(names)
    ]
    return {"partitions": partitions, "nextPageToken": ""}


async def list_collection_ids(call: Call, caller: Scope, request: dict[str, Any]) -> dict[str, Any]:
    """The collection IDs directly under a database or a document, sorted, one page at a time."""
    parent = request.get("parent", "")
    database = n.database_of(parent)
    may_use(caller, database)
    reject_past_reads(request)
    root = parent if parent.endswith("/documents") else None
    if root is None:
        n.check_document_name(parent)
    prefix = f"{parent}/"
    await _limits(call)
    stmt = (
        select(FirestoreDocument.collection)
        .where(
            FirestoreDocument.database == database,
            FirestoreDocument.collection.startswith(prefix, autoescape=True),
        )
        .distinct()
        .limit(load_settings().google_data_scan_limit + 1)
    )
    paths = list((await call.session.execute(stmt)).scalars().all())
    if len(paths) > load_settings().google_data_scan_limit:
        raise Refused("RESOURCE_EXHAUSTED", "Too many collections to list at once.", 429)
    # The first segment under the parent is a collection directly under it, however deep the rest.
    ids = sorted({path[len(prefix) :].split("/")[0] for path in paths})
    size = min(max(int(request.get("pageSize") or DEFAULT_PAGE), 1), MAX_PAGE)
    after = request.get("pageToken") or ""
    if after:
        ids = [item for item in ids if item > v.b64(after).decode()]
    page, more = ids[:size], len(ids) > size
    token = v.b64_text(page[-1].encode()) if more and page else ""
    return {"collectionIds": page, "nextPageToken": token}
