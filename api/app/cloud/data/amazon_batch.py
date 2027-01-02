"""BatchGetItem and BatchWriteItem: several items of several tables in one call.

A batch is not atomic: each item is read or written on its own, as DynamoDB does, but every
write holds its item's row lock. A request with a bad item is refused whole, before any write.
Keys of one table must be unique within the call. A read that would pass 16 MB of items is not
read; its keys are sent back as UnprocessedKeys for the caller to retry.
"""

from typing import Any

from sqlalchemy import select, tuple_

from app.cloud.call import Refused
from app.cloud.data import amazon_eval as evaluate
from app.cloud.data import amazon_keys as keys
from app.cloud.data import amazon_types as types
from app.cloud.data.amazon_common import Ask, Body, object_param, table_named
from app.cloud.data.amazon_expr import Names, invalid
from app.cloud.data.amazon_items import (
    consumed,
    names_of,
    projection_paths,
    read_units,
    write_units,
)
from app.cloud.data.amazon_store import Store, indexes_of
from app.cloud.data.tables_amazon import DynamoItem, DynamoTable

MAX_BATCH_KEYS = 100
MAX_BATCH_WRITES = 25
MAX_BATCH_BYTES = 16 * 1024 * 1024
_OPTIONS = ("ProjectionExpression", "AttributesToGet", "ConsistentRead", "ExpressionAttributeNames")


def _tables(params: dict[str, Any], name: str) -> dict[str, Any]:
    requested = object_param(params, name, required=True)
    if requested is None or not 1 <= len(requested) <= 100:
        raise invalid(
            f"1 validation error detected: Value at '{name}' failed to satisfy "
            "constraint: Map size must be between 1 and 100"
        )
    return requested


def _duplicates(parts: list[keys.KeyParts]) -> None:
    seen = {(p.hk_text, p.rk_key) for p in parts}
    if len(seen) != len(parts):
        raise invalid("Provided list of item keys contains duplicates")


def _capacity_list(ask: Ask, rows: dict[str, tuple[DynamoTable, float]]) -> list[Body] | None:
    mode = ask.params.get("ReturnConsumedCapacity", "NONE")
    if mode == "NONE":
        return None
    entries = (consumed(ask, table, units, mode) for table, units in rows.values())
    return [entry for entry in entries if entry is not None]


async def batch_get_item(ask: Ask) -> Body:
    requested = _tables(ask.params, "RequestItems")
    plans: list[tuple[DynamoTable, list[keys.KeyParts], dict[str, Any], Names]] = []
    total = 0
    for name, spec in requested.items():
        if not isinstance(spec, dict):
            raise invalid("RequestItems values must be objects")
        table = await table_named(ask, name)
        raw = spec.get("Keys")
        if not isinstance(raw, list) or not 1 <= len(raw) <= MAX_BATCH_KEYS:
            raise invalid("1 validation error detected: Keys must have 1 to 100 members")
        total += len(raw)
        parts = [keys.parts_of(table, object_param({"K": key}, "K") or {}) for key in raw]
        _duplicates(parts)
        plans.append((table, parts, spec, names_of(spec)))
    if total > MAX_BATCH_KEYS:
        raise invalid("Too many items requested for the BatchGetItem call")
    responses: dict[str, list[Any]] = {}
    unprocessed: dict[str, Any] = {}
    used = 0
    units: dict[str, tuple[DynamoTable, float]] = {}
    stopped = False
    for table, parts, spec, names in plans:
        found = await _fetch(ask, table, parts)
        shown = responses.setdefault(table.name, [])
        paths = projection_paths(spec, names)
        for part in parts:
            item = found.get((part.hk_text, part.rk_key))
            if stopped:
                unprocessed.setdefault(table.name, {"Keys": []})["Keys"].append(
                    part.attrs(keys.key_names(table))
                )
                continue
            if item is not None:
                used += types.item_size(item)
                if used > MAX_BATCH_BYTES:
                    stopped = True
                    unprocessed.setdefault(table.name, {"Keys": []})["Keys"].append(
                        part.attrs(keys.key_names(table))
                    )
                    continue
                shown.append(evaluate.project(item, paths) if paths is not None else item)
            previous = units.get(table.name, (table, 0.0))[1]
            units[table.name] = (
                table,
                previous
                + read_units(
                    types.item_size(item) if item else 0, bool(spec.get("ConsistentRead"))
                ),
            )
        names.check_all_used()
        if table.name in unprocessed:
            unprocessed[table.name] |= {k: spec[k] for k in _OPTIONS if k in spec}
    body: Body = {"Responses": responses, "UnprocessedKeys": unprocessed}
    capacity = _capacity_list(ask, units)
    if capacity is not None:
        body["ConsumedCapacity"] = capacity
    return body


async def _fetch(
    ask: Ask, table: DynamoTable, parts: list[keys.KeyParts]
) -> dict[tuple[str, str], Any]:
    """The items of one table at the given keys, read in one statement, so the read is one
    snapshot."""
    pairs = [(p.hk_text, p.rk_key) for p in parts]
    found = await ask.session.execute(
        select(DynamoItem).where(
            DynamoItem.table_id == table.id, tuple_(DynamoItem.hk, DynamoItem.rk_key).in_(pairs)
        )
    )
    return {(row.hk, row.rk_key): row.attrs for row in found.scalars()}


async def batch_write_item(ask: Ask) -> Body:
    requested = _tables(ask.params, "RequestItems")
    writes: list[tuple[DynamoTable, keys.KeyParts, dict[str, Any] | None]] = []
    for name, requests in requested.items():
        if not isinstance(requests, list) or not 1 <= len(requests) <= MAX_BATCH_WRITES:
            raise invalid(
                "1 validation error detected: Value at 'RequestItems' failed to "
                "satisfy constraint: list size must be between 1 and 25"
            )
        table = await table_named(ask, name)
        parts_seen: list[keys.KeyParts] = []
        for request in requests:
            writes_one = _one_write(table, request)
            parts_seen.append(writes_one[1])
            writes.append((table, writes_one[1], writes_one[2]))
        _duplicates(parts_seen)
    if len(writes) > MAX_BATCH_WRITES:
        raise invalid("Too many items requested for the BatchWriteItem call")
    ordered = sorted(
        range(len(writes)),
        key=lambda i: (writes[i][0].name, writes[i][1].hk_text, writes[i][1].rk_key),
    )
    units: dict[str, tuple[DynamoTable, float]] = {}
    indexes: dict[int, list[Any]] = {}
    for index in ordered:
        table, parts, after = writes[index]
        if table.id not in indexes:
            indexes[table.id] = await indexes_of(ask.session, table)
        store = Store(ask.session, table, indexes[table.id], ask.now)
        row = await store.lock_row(parts)
        await store.commit(parts, row, after)
        size = types.item_size(after) if after else 1
        previous = units.get(table.name, (table, 0.0))[1]
        units[table.name] = (table, previous + write_units(size))
    body: Body = {"UnprocessedItems": {}}
    capacity = _capacity_list(ask, units)
    if capacity is not None:
        body["ConsumedCapacity"] = capacity
    return body


def _one_write(
    table: DynamoTable, request: Any
) -> tuple[DynamoTable, keys.KeyParts, dict[str, Any] | None]:
    if not isinstance(request, dict) or len(request) != 1:
        raise invalid("Each WriteRequest needs exactly one of PutRequest or DeleteRequest")
    ((kind, body),) = request.items()
    if not isinstance(body, dict):
        raise invalid("Each WriteRequest body must be an object")
    if kind == "PutRequest":
        item = types.check_item(object_param({"I": body.get("Item")}, "I", required=True))
        return table, keys.parts_from_item(table, item), item
    if kind == "DeleteRequest":
        parts = keys.parts_of(table, object_param({"K": body.get("Key")}, "K", required=True) or {})
        return table, parts, None
    raise Refused("ValidationException", "Unknown WriteRequest kind", 400)
