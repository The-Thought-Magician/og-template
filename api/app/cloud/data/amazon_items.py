"""The single-item operations: GetItem, PutItem, UpdateItem and DeleteItem.

Each write locks the item's row (amazon_store.Store.lock_row), checks the condition against the
row it holds, then writes. A failed condition raises ConditionalCheckFailedException, which undoes
the whole call, so no write is kept when its condition is false.
"""

import math
from typing import Any

from app.cloud.data import amazon_eval as evaluate
from app.cloud.data import amazon_expr as expr
from app.cloud.data import amazon_keys as keys
from app.cloud.data import amazon_legacy as legacy
from app.cloud.data import amazon_types as types
from app.cloud.data.amazon_common import (
    Ask,
    Body,
    Detailed,
    Params,
    object_param,
    table_named,
    text_param,
)
from app.cloud.data.amazon_expr import Names, check_map_references, invalid
from app.cloud.data.amazon_store import Store, indexes_of, read_item
from app.cloud.data.tables_amazon import DynamoTable

Item = dict[str, Any]
RETURN_VALUES = ("NONE", "ALL_OLD", "UPDATED_OLD", "ALL_NEW", "UPDATED_NEW")
# PutItem and DeleteItem answer the old item only.
OLD_ONLY = ("NONE", "ALL_OLD")
CAPACITY_MODES = ("NONE", "TOTAL", "INDEXES")


def names_of(params: Params) -> Names:
    """The request's ExpressionAttributeNames and ExpressionAttributeValues, checked."""
    names = object_param(params, "ExpressionAttributeNames") or {}
    values = object_param(params, "ExpressionAttributeValues") or {}
    for found in names.values():
        if not isinstance(found, str):
            raise invalid("ExpressionAttributeNames values must be strings")
    check_map_references(names, values)
    for value in values.values():
        types.check_value(value)
    return Names(names=names, values=values)


def _enum(params: Params, name: str, allowed: tuple[str, ...], default: str) -> str:
    value = params.get(name, default)
    if value not in allowed:
        raise invalid(
            f"1 validation error detected: Value '{value}' at '{name}' failed to "
            f"satisfy constraint: Member must satisfy enum value set"
        )
    return str(value)


def consumed(ask: Ask, table: DynamoTable, units: float, mode: str | None) -> Body | None:
    """ConsumedCapacity in the shape the caller asked for. The unit counts follow the sizing
    rules as we know them (not confirmed against the cloud's own counts)."""
    setting = mode or "NONE"
    if setting not in CAPACITY_MODES:
        raise invalid(
            f"1 validation error detected: Value '{setting}' at 'ReturnConsumedCapacity' "
            "failed to satisfy constraint: Member must satisfy enum value set: "
            "[INDEXES, NONE, TOTAL]"
        )
    if setting == "NONE":
        return None
    body: Body = {"TableName": table.name, "CapacityUnits": units}
    if setting == "INDEXES":
        body["Table"] = {"CapacityUnits": units}
    return body


def read_units(size: int, consistent: bool) -> float:
    units = max(1, math.ceil(size / 4096))
    return float(units) if consistent else units / 2


def write_units(size: int) -> float:
    return float(max(1, math.ceil(size / 1024)))


def _condition(params: Params, names: Names) -> tuple[Any, ...] | None:
    """The condition of a write: ConditionExpression, or the legacy Expected. Not both."""
    text = text_param(params, "ConditionExpression", low=1, high=4096)
    old = legacy.expected(params)
    if text is not None and old is not None:
        raise invalid(
            "Can not use both expression and non-expression parameters in the same "
            "request: Non-expression parameters: {Expected} Expression parameters: "
            "{ConditionExpression}"
        )
    if text is not None:
        return expr.condition(text, names)
    return old


def _check_condition(
    node: tuple[Any, ...] | None, before: Item, names: Names, params: Params
) -> None:
    if node is None or evaluate.evaluate(node, before, names):
        return
    fields: Body = {}
    if params.get("ReturnValuesOnConditionCheckFailure") == "ALL_OLD" and before:
        fields["Item"] = before
    raise Detailed("ConditionalCheckFailedException", "The conditional request failed", 400, fields)


async def _table(ask: Ask, *, lock: bool = False) -> DynamoTable:
    table = await table_named(
        ask, text_param(ask.params, "TableName", required=True, low=1, high=1024) or "", lock=lock
    )
    return table


def _key_param(params: Params) -> Item:
    # A missing Key is refused by object_param itself, so only a present key reaches this line.
    return object_param(params, "Key", required=True) or {}


def _key_names(table: DynamoTable) -> set[str]:
    hash_name, range_name = keys.key_names(table)
    return {hash_name} | ({range_name} if range_name else set())


async def get_item(ask: Ask) -> Body:
    table = await _table(ask)
    parts = keys.parts_of(table, _key_param(ask.params))
    names = names_of(ask.params)
    paths = projection_paths(ask.params, names)
    names.check_all_used()
    found = await read_item(ask.session, table, parts)
    body: Body = {}
    if found is not None:
        body["Item"] = evaluate.project(found, paths) if paths is not None else found
    unit = read_units(
        types.item_size(found) if found else 0, bool(ask.params.get("ConsistentRead"))
    )
    capacity = consumed(ask, table, unit, ask.params.get("ReturnConsumedCapacity"))
    if capacity is not None:
        body["ConsumedCapacity"] = capacity
    return body


def projection_paths(params: Params, names: Names) -> list[tuple[Any, ...]] | None:
    """The attributes to return: ProjectionExpression, or the legacy AttributesToGet."""
    text = text_param(params, "ProjectionExpression", low=1, high=4096)
    listed = params.get("AttributesToGet")
    if text is not None and listed is not None:
        raise invalid(
            "Can not use both expression and non-expression parameters in the same "
            "request: Non-expression parameters: {AttributesToGet} Expression "
            "parameters: {ProjectionExpression}"
        )
    if text is not None:
        return expr.projection(text, names)
    if listed is None:
        return None
    if not isinstance(listed, list) or not listed:
        raise invalid("AttributesToGet must be a non-empty list")
    return [("path", (("name", str(name)),)) for name in listed]


async def put_item(ask: Ask) -> Body:
    table = await _table(ask)
    item = types.check_item(object_param(ask.params, "Item", required=True))
    parts = keys.parts_from_item(table, item)
    names = names_of(ask.params)
    node = _condition(ask.params, names)
    names.check_all_used()
    store = Store(ask.session, table, await indexes_of(ask.session, table), ask.now)
    row = await store.lock_row(parts)
    before = row.attrs or {}
    _check_condition(node, before, names, ask.params)
    await store.commit(parts, row, item)
    body: Body = {}
    returned = _enum(ask.params, "ReturnValues", OLD_ONLY, "NONE")
    if returned == "ALL_OLD" and before:
        body["Attributes"] = before
    units = write_units(types.item_size(item))
    capacity = consumed(ask, table, units, ask.params.get("ReturnConsumedCapacity"))
    if capacity is not None:
        body["ConsumedCapacity"] = capacity
    return body


def _touched(actions: list[tuple[str, Any, Any]]) -> set[str]:
    names: set[str] = set()
    for _, target, _ in actions:
        names.add(target[1][0][1])
    return names


async def update_item(ask: Ask) -> Body:
    table = await _table(ask)
    parts = keys.parts_of(table, _key_param(ask.params))
    names = names_of(ask.params)
    node = _condition(ask.params, names)
    actions = _actions(ask.params, names, table)
    names.check_all_used()
    store = Store(ask.session, table, await indexes_of(ask.session, table), ask.now)
    row = await store.lock_row(parts)
    before = row.attrs or {}
    _check_condition(node, before, names, ask.params)
    base = dict(before) if before else dict(parts.attrs(keys.key_names(table)))
    after = evaluate.update_item(base, actions, names)
    types.check_item(after)
    await store.commit(parts, row, after)
    body: Body = {}
    returned = _enum(ask.params, "ReturnValues", RETURN_VALUES, "NONE")
    touched = _touched(actions)
    if returned == "ALL_OLD" and before:
        body["Attributes"] = before
    elif returned == "ALL_NEW":
        body["Attributes"] = after
    elif returned == "UPDATED_OLD":
        shown = {k: v for k, v in before.items() if k in touched}
        if shown:
            body["Attributes"] = shown
    elif returned == "UPDATED_NEW":
        shown = {k: v for k, v in after.items() if k in touched}
        if shown:
            body["Attributes"] = shown
    units = write_units(types.item_size(after))
    capacity = consumed(ask, table, units, ask.params.get("ReturnConsumedCapacity"))
    if capacity is not None:
        body["ConsumedCapacity"] = capacity
    return body


def _actions(params: Params, names: Names, table: DynamoTable) -> list[tuple[str, Any, Any]]:
    text = text_param(params, "UpdateExpression", low=1, high=4096)
    old = params.get("AttributeUpdates")
    if text is not None and old is not None:
        raise invalid(
            "Can not use both expression and non-expression parameters in the same "
            "request: Non-expression parameters: {AttributeUpdates} Expression "
            "parameters: {UpdateExpression}"
        )
    actions = expr.update(text, names) if text is not None else legacy.attribute_updates(params)
    for _, target, _ in actions:
        if target[1][0][1] in _key_names(table):
            raise invalid(
                "Cannot update attribute " + target[1][0][1] + ". This attribute is part of the key"
            )
    return actions


async def delete_item(ask: Ask) -> Body:
    table = await _table(ask)
    parts = keys.parts_of(table, _key_param(ask.params))
    names = names_of(ask.params)
    node = _condition(ask.params, names)
    names.check_all_used()
    store = Store(ask.session, table, await indexes_of(ask.session, table), ask.now)
    row = await store.lock_row(parts)
    before = row.attrs or {}
    _check_condition(node, before, names, ask.params)
    await store.commit(parts, row, None)
    body: Body = {}
    if _enum(ask.params, "ReturnValues", OLD_ONLY, "NONE") == "ALL_OLD" and before:
        body["Attributes"] = before
    units = write_units(types.item_size(before) if before else 1)
    capacity = consumed(ask, table, units, ask.params.get("ReturnConsumedCapacity"))
    if capacity is not None:
        body["ConsumedCapacity"] = capacity
    return body
