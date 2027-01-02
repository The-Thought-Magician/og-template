"""Firestore pipelines (ExecutePipeline): a source, then stages in order, each on the documents the
stage before it gave.

A pipeline is read from the JSON form of the request. Its sources are the database, a collection,
a collection group, a list of documents or literals. Its stages are where, sort, select,
add_fields, remove_fields, limit, offset, aggregate, distinct, replace_with, sample, let, unnest,
find_nearest, union, subcollection, delete and update; the last two write. Expressions are
evaluated by google_pipeline_fn, and the aggregates by google_pipeline_agg.

Inside a transaction the reads are kept as a read-write transaction keeps them, and a pipeline with
a write stage needs a read-write transaction with autoCommitTransaction set: its writes are checked
against the reads and applied at the end, or not at all. A stage that this server does not run is
refused by its name with the cloud's error.
"""

from typing import Any

from sqlalchemy import select

from app.cloud.call import Call, Refused
from app.cloud.data import google_documents as docs
from app.cloud.data import google_names as n
from app.cloud.data import google_pipeline_stages as stages
from app.cloud.data import google_query as query
from app.cloud.data import google_txn as txn
from app.cloud.data import google_values as v
from app.cloud.data.google_filter import field_path
from app.cloud.data.google_names import Scope
from app.cloud.data.google_pipeline_agg import AGGREGATES, apply_aggregate
from app.cloud.data.google_pipeline_base import Env
from app.cloud.data.google_pipeline_fn import NOT_BUILT as FUNCTIONS_NOT_BUILT
from app.cloud.data.google_pipeline_fn import evaluate, truthy
from app.cloud.data.google_pipeline_stages import Item, Plan, map_items
from app.cloud.data.google_transforms import put_at
from app.cloud.data.settings_google import load as load_settings
from app.cloud.data.tables_google import FirestoreDocument

__all__ = ["Item", "execute"]

SOURCES = ("database", "collection", "collection_group", "documents", "literals")
STAGES = (
    "where",
    "sort",
    "select",
    "add_fields",
    "remove_fields",
    "limit",
    "offset",
    "aggregate",
    "distinct",
    "replace_with",
    "sample",
    "let",
    "unnest",
    "find_nearest",
    "union",
    "subcollection",
    "delete",
    "update",
)
NOT_BUILT = {
    "search": "Search stages need the search service, which this server does not run.",
}
MAX_STAGES = 100


def _bad(message: str) -> Refused:
    return Refused("INVALID_ARGUMENT", message, 400)


def _stage_args(stage: dict[str, Any]) -> list[dict[str, Any]]:
    args = stage.get("args") or []
    if not isinstance(args, list):
        raise _bad("A stage's arguments are a list.")
    return args


async def _scan(call: Call, stmt: Any) -> list[FirestoreDocument]:
    """The rows of a source, at most the scan limit of them."""
    await query._limits(call)
    limit = load_settings().google_data_scan_limit
    rows = list((await call.session.execute(stmt.limit(limit + 1))).scalars().all())
    if len(rows) > limit:
        raise Refused(
            "RESOURCE_EXHAUSTED",
            "The pipeline reads more documents than this server allows in one call.",
            429,
        )
    return rows


def _items(rows: list[FirestoreDocument], call: Call) -> list[Item]:
    return [Item(row.name, row.fields, row, Env(call.now)) for row in rows]


async def _source(call: Call, database: str, stage: dict[str, Any]) -> list[Item]:
    name = stage.get("name", "")
    args = _stage_args(stage)
    if name == "literals":
        return stages.literals(args, call.now)
    if name == "database":
        stmt = select(FirestoreDocument).where(FirestoreDocument.database == database)
        return _items(await _scan(call, stmt.order_by(FirestoreDocument.name)), call)
    if name == "collection":
        path = _reference(args, 0)
        if not path.startswith("/"):
            raise _bad("A collection source is a path that starts with a slash.")
        full = f"{database}/documents{path}"
        n.check_collection_name(full)
        stmt = select(FirestoreDocument).where(
            FirestoreDocument.database == database, FirestoreDocument.collection == full
        )
        return _items(await _scan(call, stmt.order_by(FirestoreDocument.name)), call)
    if name == "collection_group":
        if len(args) != 2 or args[1].get("stringValue") is None:
            raise _bad("A collection group source names the collection ID.")
        stmt = select(FirestoreDocument).where(
            FirestoreDocument.database == database,
            FirestoreDocument.collection_id == args[1]["stringValue"],
        )
        return _items(await _scan(call, stmt.order_by(FirestoreDocument.name)), call)
    # documents
    names = [_reference(args, index) for index in range(len(args))]
    out: list[Item] = []
    for full in names:
        found_db, _ = n.check_document_name(full)
        if found_db != database:
            raise _bad("All documents of a source are in the pipeline's database.")
        row = await docs.row_of(call.session, database, full)
        if row is not None:
            out.append(Item(row.name, row.fields, row, Env(call.now)))
    return out


def _reference(args: list[dict[str, Any]], index: int) -> str:
    if index >= len(args) or "referenceValue" not in args[index]:
        raise _bad("A source needs a reference value.")
    return args[index]["referenceValue"]


def _sorted(items: list[Item], orderings: list[dict[str, Any]]) -> list[Item]:
    """A stable sort by each ordering in turn, the last one first. An absent value sorts first."""
    keyed = []
    for order in orderings:
        body = order.get("mapValue", {}).get("fields", {})
        direction = body.get("direction", {}).get("stringValue", "ascending")
        if direction not in ("ascending", "descending") or "expression" not in body:
            raise _bad("An ordering is an expression with ascending or descending.")
        keyed.append((body["expression"], direction == "descending"))
    out = list(items)
    for expr, descending in reversed(keyed):

        def key(item: Item, expr: dict[str, Any] = expr) -> tuple[Any, ...]:
            value = evaluate(expr, item.fields, item.name, env=item.env)
            return (0,) if value is None else (1, _sort_key(value))

        out.sort(key=key, reverse=descending)
    return out


def _sort_key(value: dict[str, Any]) -> tuple[Any, ...]:
    return v.sort_key(value)


def _without(fields: dict[str, Any], segments: list[str]) -> None:
    node = fields
    for segment in segments[:-1]:
        child = node.get(segment)
        if not isinstance(child, dict) or "mapValue" not in child:
            return
        node = child["mapValue"]["fields"]
    node.pop(segments[-1], None)


def _base_env(items: list[Item]) -> Env:
    return items[0].env if items else Env()


def _stage(item_list: list[Item], stage: dict[str, Any]) -> list[Item]:
    """The stages that only reshape the documents they are given."""
    name = stage.get("name", "")
    args = _stage_args(stage)
    if name == "where":
        condition = _one(args)
        return [i for i in item_list if truthy(evaluate(condition, i.fields, i.name, env=i.env))]
    if name == "sort":
        return _sorted(item_list, args)
    if name == "limit":
        return item_list[: _count(args)]
    if name == "offset":
        return item_list[_count(args) :]
    if name == "select":
        out = []
        for item in item_list:
            fields: dict[str, Any] = {}
            for alias, expr in map_items(args[0] if args else None):
                value = evaluate(expr, item.fields, item.name, env=item.env)
                if value is not None:
                    put_at(fields, field_path(alias), value)
            out.append(Item(None, fields, None, item.env))
        return out
    if name == "add_fields":
        out = []
        for item in item_list:
            fields = dict(item.fields)
            for alias, expr in map_items(args[0] if args else None):
                value = evaluate(expr, item.fields, item.name, env=item.env)
                if value is not None:
                    put_at(fields, field_path(alias), value)
            out.append(Item(item.name, fields, item.row, item.env))
        return out
    if name == "remove_fields":
        out = []
        for item in item_list:
            fields = dict(item.fields)
            for ref in args:
                if "fieldReferenceValue" not in ref:
                    raise _bad("remove_fields names fields by reference.")
                _without(fields, field_path(ref["fieldReferenceValue"]))
            out.append(Item(item.name, fields, item.row, item.env))
        return out
    if name == "replace_with":
        source = _one(args)
        out = []
        for item in item_list:
            value = evaluate(source, item.fields, item.name, env=item.env)
            if value is not None and "mapValue" in value:
                out.append(Item(None, value["mapValue"].get("fields", {}), None, item.env))
        return out
    if name == "distinct":
        return _distinct(item_list, args)
    if name == "aggregate":
        return _aggregate(item_list, args)
    raise Refused("UNIMPLEMENTED", f"The pipeline stage {name} is not known here.", 501)


def _refuse_unbuilt(value: object) -> None:
    """A function this server does not build is refused when the stage is read, whatever the
    documents hold, as Firestore refuses it. Walks the whole argument tree."""
    if isinstance(value, dict):
        call = value.get("functionValue")
        if isinstance(call, dict) and call.get("name") in FUNCTIONS_NOT_BUILT:
            name = call["name"]
            raise Refused("UNIMPLEMENTED", f"The function {name} is not built on this server.", 501)
        for child in value.values():
            _refuse_unbuilt(child)
    elif isinstance(value, list):
        for child in value:
            _refuse_unbuilt(child)


def _one(args: list[dict[str, Any]]) -> dict[str, Any]:
    if len(args) != 1:
        raise _bad("This stage takes one expression.")
    return args[0]


def _count(args: list[dict[str, Any]]) -> int:
    value = args[0] if args else {}
    if "integerValue" not in value or int(value["integerValue"]) < 0:
        raise _bad("The count is a whole number, not negative.")
    return int(value["integerValue"])


def _distinct(items: list[Item], args: list[dict[str, Any]]) -> list[Item]:
    entries = map_items(args[0] if args else None)
    seen: set[tuple[Any, ...]] = set()
    out: list[Item] = []
    for item in items:
        values = [
            (alias, evaluate(expr, item.fields, item.name, env=item.env)) for alias, expr in entries
        ]
        key = tuple(None if value is None else v.sort_key(value) for _, value in values)
        if key in seen:
            continue
        seen.add(key)
        fields: dict[str, Any] = {}
        for alias, value in values:
            if value is not None:
                put_at(fields, field_path(alias), value)
        out.append(Item(None, fields, None, item.env))
    return out


def _aggregate(items: list[Item], args: list[dict[str, Any]]) -> list[Item]:
    accumulators = map_items(args[0] if args else None)
    for _, expr in accumulators:
        call = expr.get("functionValue")
        if call is None:
            raise _bad("An aggregate is a function, such as sum of a field.")
        if call.get("name") not in AGGREGATES:
            name = call.get("name")
            message = f"The aggregate {name} is not built on this server."
            raise Refused("UNIMPLEMENTED", message, 501)
    groups = map_items(args[1]) if len(args) > 1 and args[1] else []
    buckets: dict[tuple[Any, ...], tuple[list[tuple[str, Any]], list[Item]]] = {}
    for item in items:
        values = [
            (alias, evaluate(expr, item.fields, item.name, env=item.env)) for alias, expr in groups
        ]
        key = tuple(None if value is None else v.sort_key(value) for _, value in values)
        if key not in buckets:
            buckets[key] = (values, [])
        buckets[key][1].append(item)
    if not groups and not buckets:
        buckets[()] = ([], [])
    out: list[Item] = []
    for values, members in buckets.values():
        fields: dict[str, Any] = {}
        for alias, value in values:
            if value is not None:
                put_at(fields, field_path(alias), value)
        for alias, accumulator in accumulators:
            fn = accumulator["functionValue"]
            arguments = fn.get("args") or []
            column = (
                [evaluate(arguments[0], m.fields, m.name, env=m.env) for m in members]
                if arguments
                else []
            )
            value = apply_aggregate(fn["name"], column, len(members))
            if value is not None:
                put_at(fields, field_path(alias), value)
        out.append(Item(None, fields, None, _base_env(members)))
    return out


async def _apply(
    call: Call, database: str, items: list[Item], stage: dict[str, Any], writes: list[Plan] | None
) -> list[Item]:
    """One stage after the source. The stages that need the database or plan writes are here."""
    name = stage.get("name", "")
    if name in NOT_BUILT:
        raise Refused("UNIMPLEMENTED", NOT_BUILT[name], 501)
    if name in SOURCES:
        raise _bad("A source is the first stage only.")
    args = _stage_args(stage)
    _refuse_unbuilt(args)
    options = stage.get("options") or {}
    if name == "sample":
        return stages.sample(items, args)
    if name == "let":
        return stages.let(items, args)
    if name == "unnest":
        return stages.unnest(items, args, options)
    if name == "find_nearest":
        return stages.find_nearest(items, args, options)
    if name == "delete":
        return stages.plan_delete(items, writes)
    if name == "update":
        return stages.plan_update(items, args, call.now, writes)
    if name == "union":

        async def run(other: list[dict[str, Any]]) -> list[Item]:
            return await _run(call, database, other, None)

        return await stages.union(items, args, run)
    if name == "subcollection":
        return await stages.subcollection(call, database, items, args)
    return _stage(items, stage)


async def _run(
    call: Call, database: str, pipeline_stages: list[dict[str, Any]], writes: list[Plan] | None
) -> list[Item]:
    """The items of a pipeline: its source, then each stage in order. `writes` is None inside a
    union, where a write stage is refused."""
    if not pipeline_stages or len(pipeline_stages) > MAX_STAGES:
        raise _bad(f"A pipeline has 1 to {MAX_STAGES} stages.")
    first = pipeline_stages[0]
    if first.get("name") not in SOURCES:
        raise _bad(
            "A pipeline starts with a source: database, collection, collection_group, "
            "documents or literals."
        )
    items = await _source(call, database, first)
    for stage in pipeline_stages[1:]:
        items = await _apply(call, database, items, stage, writes)
    return items


async def _open(call: Call, database: str, request: dict[str, Any]) -> tuple[Any, str | None]:
    """The transaction the pipeline runs in, and its token when this call made it. A new one is
    read-only unless it asks for read-write."""
    if request.get("newTransaction") is not None:
        options = request["newTransaction"] or {}
        token = (await txn.begin(call, database, "readWrite" not in options))["transaction"]
        return await txn.use(call, database, token), token
    if request.get("transaction"):
        return await txn.use(call, database, request["transaction"]), None
    return None, None


async def _apply_plans(call: Call, database: str, plans: list[Plan]) -> None:
    """Applies the planned writes, once the names are locked and the reads checked."""
    for plan in plans:
        if plan.kind == "delete":
            row = await docs.row_of(call.session, database, plan.name)
            if row is not None:
                await call.session.delete(row)
                await call.session.flush()
        else:
            await docs.stored_write(call.session, database, plan.name, plan.fields or {}, call.now)


async def execute(call: Call, caller: Scope, request: dict[str, Any]) -> list[dict[str, Any]]:
    """Runs one pipeline and answers its results in one response."""
    database = n.database_of(request.get("database", ""))
    docs.may_use(caller, database)
    docs.reject_past_reads(request)
    open_txn, new_token = await _open(call, database, request)
    auto = request.get("autoCommitTransaction") is True
    if auto and open_txn is None:
        raise _bad("autoCommitTransaction is set only with a transaction or a new transaction.")
    pipeline = (request.get("structuredPipeline") or {}).get("pipeline") or {}
    plans: list[Plan] = []
    items = await _run(call, database, pipeline.get("stages") or [], plans)
    reads = [
        (item.name, item.row.update_time)
        for item in items
        if item.name is not None and item.row is not None
    ]
    if open_txn is not None:
        await txn.remember(call.session, open_txn, reads)
    if plans:
        if open_txn is None or open_txn.read_only or not auto:
            raise _bad(
                "A pipeline with delete or update needs a read-write transaction with "
                "autoCommitTransaction set on this server."
            )
        await txn.lock_names(call.session, database, [plan.name for plan in plans])
    if open_txn is not None and auto:
        await txn.check_reads(call.session, open_txn)
        await _apply_plans(call, database, plans)
        await txn.finish(call.session, open_txn)
    results = []
    for item in items:
        document: dict[str, Any] = {"fields": item.fields}
        if item.name is not None:
            document["name"] = item.name
        if item.row is not None:
            document["createTime"] = v.time_text(item.row.create_time)
            document["updateTime"] = v.time_text(item.row.update_time)
        results.append(document)
    answer: dict[str, Any] = {"results": results, "executionTime": v.time_text(call.now)}
    if new_token is not None:
        answer["transaction"] = new_token
    return [answer]
