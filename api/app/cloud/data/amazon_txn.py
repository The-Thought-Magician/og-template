"""TransactWriteItems and TransactGetItems, and the idempotency token of a transactional call.

A transaction runs in the call's own database transaction. Every item's row is locked, in one
order for all calls, so two transactions cannot wait on each other in a circle. Every condition
is checked against the locked rows; if any fails, the call is refused with a
TransactionCanceledException that lists one reason per item, in request order, and nothing is
written.

A ClientRequestToken makes a write call idempotent for ten minutes. The same token with the same
request returns the first answer; with a different request it is refused as a mismatch.
"""

import hashlib
import json
from datetime import timedelta
from typing import Any

from sqlalchemy import select, tuple_
from sqlalchemy.dialects.postgresql import insert as pg_insert

from app.cloud.call import Refused
from app.cloud.data import amazon_eval as evaluate
from app.cloud.data import amazon_expr as expr
from app.cloud.data import amazon_keys as keys
from app.cloud.data import amazon_types as types
from app.cloud.data.amazon_common import Ask, Body, Detailed, object_param, table_named, text_param
from app.cloud.data.amazon_expr import Names, invalid
from app.cloud.data.amazon_items import consumed, names_of, projection_paths, read_units
from app.cloud.data.amazon_store import Store, indexes_of
from app.cloud.data.settings_amazon import dynamo_settings
from app.cloud.data.tables_amazon import DynamoItem, DynamoTable, DynamoToken

MAX_ITEMS = 100
MAX_BYTES = 4 * 1024 * 1024
ACTIONS = ("ConditionCheck", "Put", "Delete", "Update")
REFUSED_CODE = "TransactionCanceledException"


def _items(params: dict[str, Any], name: str) -> list[Any]:
    items = params.get(name)
    if not isinstance(items, list) or not 1 <= len(items) <= MAX_ITEMS:
        raise invalid(
            f"1 validation error detected: Value at '{name}' failed to satisfy "
            "constraint: Member must have length between 1 and 100"
        )
    return items


def _fingerprint(params: dict[str, Any]) -> str:
    """A digest of the request without its token, so the same request matches itself."""
    body = {k: v for k, v in params.items() if k != "ClientRequestToken"}
    return hashlib.sha256(json.dumps(body, sort_keys=True).encode()).hexdigest()


async def idempotent(ask: Ask, run: Any) -> Body:
    """Runs a write call once per token. A token is kept for the settings' minutes after it
    completes; a repeat inside that time gets the first answer, or a mismatch error."""
    token = text_param(ask.params, "ClientRequestToken", low=1, high=36)
    if token is None:
        return await run()
    digest = hashlib.sha256(f"{ask.caller.key_id}/{token}".encode()).hexdigest()
    fingerprint = _fingerprint(ask.params)
    await ask.session.execute(
        pg_insert(DynamoToken)
        .values(
            token=digest,
            cloud_key=ask.caller.key_id,
            payload=fingerprint,
            response=None,
            created_at=ask.now,
        )
        .on_conflict_do_nothing(index_elements=["token"])
    )
    row = (
        await ask.session.execute(
            select(DynamoToken).where(DynamoToken.token == digest).with_for_update()
        )
    ).scalar_one()
    keep = timedelta(minutes=dynamo_settings().token_minutes)
    if row.response is not None and ask.now - row.created_at <= keep:
        if row.payload != fingerprint:
            raise Refused(
                "IdempotentParameterMismatchException",
                "The request uses the same client token as a previous, but non-identical request.",
                400,
            )
        return row.response
    row.payload = fingerprint
    row.created_at = ask.now
    body = await run()
    row.response = body
    return body


def _key_of(table: DynamoTable, node: dict[str, Any]) -> keys.KeyParts:
    return keys.parts_of(table, object_param(node, "Key", required=True) or {})


async def _plan(
    ask: Ask, entry: Any
) -> tuple[DynamoTable, Any, keys.KeyParts, dict[str, Any] | None]:
    """One transaction item checked for its shape: its table, its action, its key and, for a
    write, its new item."""
    if not isinstance(entry, dict) or len(entry) != 1:
        raise invalid("Each TransactItems entry needs exactly one action")
    ((action, body),) = entry.items()
    if action not in ACTIONS or not isinstance(body, dict):
        raise invalid("Unknown transaction action")
    table = await table_named(
        ask, text_param(body, "TableName", required=True, low=1, high=1024) or ""
    )
    if action == "Put":
        item = types.check_item(object_param(body, "Item", required=True))
        return table, action, keys.parts_from_item(table, item), item
    return table, action, _key_of(table, body), None


def _reason(code: str, message: str, before: dict[str, Any] | None, shown: bool) -> dict[str, Any]:
    reason: dict[str, Any] = {"Code": code, "Message": message}
    if shown and before:
        reason["Item"] = before
    return reason


async def transact_write_items(ask: Ask) -> Body:
    async def run() -> Body:
        return await _transact_write(ask)

    return await idempotent(ask, run)


async def _transact_write(ask: Ask) -> Body:
    raw = _items(ask.params, "TransactItems")
    plans: list[tuple[DynamoTable, str, keys.KeyParts, dict[str, Any] | None, Any]] = []
    total = 0
    seen: set[tuple[str, str, str]] = set()
    for entry in raw:
        table, action, parts, item = await _plan(ask, entry)
        body = next(iter(entry.values()))
        if action == "Update" and body.get("UpdateExpression") is None:
            raise invalid("An update action needs an UpdateExpression")
        if action == "ConditionCheck" and body.get("ConditionExpression") is None:
            raise invalid("A condition check needs a ConditionExpression")
        marker = (table.name, parts.hk_text, parts.rk_key)
        if marker in seen:
            raise invalid("Transaction request cannot include multiple operations on one item")
        seen.add(marker)
        if item is not None:
            total += types.item_size(item)
        plans.append((table, action, parts, item, body))
    if total > MAX_BYTES:
        raise invalid("Transaction request cannot include items with more than 4 MB of data")
    results, reasons = await _apply(ask, plans)
    if any(reason["Code"] != "None" for reason in reasons):
        codes = ", ".join(reason["Code"] for reason in reasons)
        raise Detailed(
            REFUSED_CODE,
            "Transaction cancelled, please refer cancellation reasons "
            f"for specific reasons [{codes}]",
            400,
            {"CancellationReasons": reasons},
        )
    body: Body = {}
    units: dict[str, tuple[DynamoTable, float]] = {}
    for table, size in results:
        previous = units.get(table.name, (table, 0.0))[1]
        units[table.name] = (table, previous + read_units(size, True))
    capacity = [
        consumed(ask, table, units_, ask.params.get("ReturnConsumedCapacity"))
        for table, units_ in units.values()
    ]
    if ask.params.get("ReturnConsumedCapacity", "NONE") != "NONE":
        body["ConsumedCapacity"] = [c for c in capacity if c is not None]
    return body


async def _apply(
    ask: Ask, plans: list[Any]
) -> tuple[list[tuple[DynamoTable, int]], list[dict[str, Any]]]:
    """Locks each item in one order, evaluates each, and writes them all when every one passes.
    The reasons come back in request order."""
    order = sorted(
        range(len(plans)), key=lambda i: (plans[i][0].name, plans[i][2].hk_text, plans[i][2].rk_key)
    )
    stores: dict[int, Store] = {}
    rows: dict[int, Any] = {}
    for index in order:
        table, _, parts, _, _ = plans[index]
        if table.id not in stores:
            stores[table.id] = Store(
                ask.session, table, await indexes_of(ask.session, table), ask.now
            )
        rows[index] = await stores[table.id].lock_row(parts)
    reasons: list[dict[str, Any] | None] = [None] * len(plans)
    failed = False
    for index, (table, action, parts, item, body) in enumerate(plans):
        names = names_of(body)
        before = rows[index].attrs or {}
        node = _condition_of(body, names)
        # The update expression is read by _after. The names and values are checked once both
        # expressions are read, before the condition is judged, as DynamoDB validates first.
        after = _after(action, before, body, table, item, names)
        names.check_all_used()
        if node is not None and not evaluate.evaluate(node, before, names):
            failed = True
            reasons[index] = _reason(
                "ConditionalCheckFailed",
                "The conditional request failed",
                before,
                body.get("ReturnValuesOnConditionCheckFailure") == "ALL_OLD",
            )
            continue
        reasons[index] = {"Code": "None"}
        plans[index] = (table, action, parts, after, body)
    if failed:
        return [], [r or {"Code": "None"} for r in reasons]
    written: list[tuple[DynamoTable, int]] = []
    for index in order:
        table, action, parts, after, _ = plans[index]
        if action == "ConditionCheck":
            continue
        store = stores[table.id]
        await store.commit(parts, rows[index], after)
        written.append((table, types.item_size(after) if after else 1))
    return written, [r or {"Code": "None"} for r in reasons]


def _condition_of(body: dict[str, Any], names: Names) -> tuple[Any, ...] | None:
    text = text_param(body, "ConditionExpression", low=1, high=4096)
    if text is None:
        return None
    return expr.condition(text, names)


def _after(
    action: str,
    before: dict[str, Any],
    body: dict[str, Any],
    table: DynamoTable,
    item: dict[str, Any] | None,
    names: Names,
) -> dict[str, Any] | None:
    """The item after a write: the new item for a Put, the updated one for an Update, none for
    a Delete, and the row unchanged for a ConditionCheck."""
    if action == "Put":
        return item
    if action == "Delete":
        return None
    if action == "ConditionCheck":
        return before or None
    text = text_param(body, "UpdateExpression", low=1, high=4096)
    actions = expr.update(text or "", names)
    base = (
        dict(before)
        if before
        else dict(
            keys.parts_of(table, object_param(body, "Key", required=True) or {}).attrs(
                keys.key_names(table)
            )
        )
    )
    after = evaluate.update_item(base, actions, names)
    types.check_item(after)
    return after


async def transact_get_items(ask: Ask) -> Body:
    raw = _items(ask.params, "TransactItems")
    plans: list[tuple[DynamoTable, keys.KeyParts, Names, Any]] = []
    for entry in raw:
        if not isinstance(entry, dict) or set(entry) != {"Get"}:
            raise invalid("Each TransactItems entry for TransactGetItems must be a Get")
        body = entry["Get"]
        if not isinstance(body, dict):
            raise invalid("Get must be an object")
        table = await table_named(
            ask, text_param(body, "TableName", required=True, low=1, high=1024) or ""
        )
        parts = _key_of(table, body)
        names = names_of(body)
        plans.append((table, parts, names, projection_paths(body, names)))
    found: dict[str, dict[tuple[str, str], Any]] = {}
    responses: list[Body] = []
    units: dict[str, tuple[DynamoTable, float]] = {}
    for table, parts, names, paths in plans:
        if table.name not in found:
            found[table.name] = await _fetch_table(
                ask, table, [p for t, p, *_ in plans if t.name == table.name]
            )
        row = found[table.name].get((parts.hk_text, parts.rk_key))
        names.check_all_used()
        if row is None:
            responses.append({})
        else:
            responses.append({"Item": evaluate.project(row, paths) if paths is not None else row})
        previous = units.get(table.name, (table, 0.0))[1]
        units[table.name] = (table, previous + read_units(types.item_size(row) if row else 0, True))
    body_out: Body = {"Responses": responses}
    mode = ask.params.get("ReturnConsumedCapacity", "NONE")
    if mode != "NONE":
        body_out["ConsumedCapacity"] = [
            c for c in (consumed(ask, t, u, mode) for t, u in units.values()) if c
        ]
    return body_out


async def _fetch_table(
    ask: Ask, table: DynamoTable, parts: list[keys.KeyParts]
) -> dict[tuple[str, str], Any]:
    pairs = [(p.hk_text, p.rk_key) for p in parts]
    result = await ask.session.execute(
        select(DynamoItem).where(
            DynamoItem.table_id == table.id, tuple_(DynamoItem.hk, DynamoItem.rk_key).in_(pairs)
        )
    )
    return {(row.hk, row.rk_key): row.attrs for row in result.scalars()}
