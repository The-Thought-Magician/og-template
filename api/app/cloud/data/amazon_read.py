"""Query and Scan, on a table or an index, with their filters, projections and pages.

A page is read in the order of the sort key (Query) or of the key space (Scan), from the row after
the ExclusiveStartKey. One call reads at most `Limit` items or 1 MB of data, whichever comes first,
and gives LastEvaluatedKey when there may be more. A key condition is split on the key attributes;
anything else in it is refused, because the order cannot answer it.
"""

from dataclasses import dataclass
from typing import Any

from sqlalchemy import func, select, tuple_
from sqlalchemy.sql.elements import ColumnElement

from app.cloud.data import amazon_eval as evaluate
from app.cloud.data import amazon_expr as expr
from app.cloud.data import amazon_keys as keys
from app.cloud.data import amazon_legacy as legacy
from app.cloud.data import amazon_types as types
from app.cloud.data.amazon_common import (
    Ask,
    Body,
    Params,
    int_param,
    object_param,
    table_named,
    text_param,
)
from app.cloud.data.amazon_expr import Names, invalid
from app.cloud.data.amazon_items import consumed, names_of, projection_paths, read_units
from app.cloud.data.tables_amazon import DynamoIndex, DynamoIndexItem, DynamoItem, DynamoTable

Item = dict[str, Any]
PAGE_BYTES = 1024 * 1024
# The most rows one page reads when the call gives no Limit; a page then ends with a position.
DEFAULT_LIMIT = 10_000
# The most rows one page loads from the database, whatever Limit says; a page with more rows
# left to read then says so with a position.
MAX_PAGE_ROWS = 10_000
SELECTS = ("ALL_ATTRIBUTES", "ALL_PROJECTED_ATTRIBUTES", "SPECIFIC_ATTRIBUTES", "COUNT")
TYPED = {"S": "rk_s", "N": "rk_n", "B": "rk_b"}
COMPARE_OPS = ("=", "<", "<=", ">", ">=")


@dataclass(frozen=True)
class Row:
    """One row of a page: the item (projected, for an index) and the key that a LastEvaluatedKey
    would hold for it."""

    item: Item
    key: Item
    size: int


@dataclass(frozen=True)
class Target:
    """What a read runs on: the table, and the index when the call names one."""

    table: DynamoTable
    index: DynamoIndex | None

    @property
    def hash_name(self) -> str:
        if self.index is None:
            return keys.key_names(self.table)[0]
        return keys.index_hash_name(self.index)

    @property
    def range_name(self) -> str | None:
        if self.index is None:
            return keys.key_names(self.table)[1]
        return keys.index_range_name(self.index)

    @property
    def entity(self) -> Any:
        return DynamoItem if self.index is None else DynamoIndexItem


async def target_of(ask: Ask, table: DynamoTable) -> Target:
    """The table, or the index the call names, which must be one of the table's."""
    name = text_param(ask.params, "IndexName", low=3, high=255)
    if name is None:
        return Target(table, None)
    found = await ask.session.execute(
        select(DynamoIndex).where(DynamoIndex.table_id == table.id, DynamoIndex.name == name)
    )
    index = found.scalar_one_or_none()
    if index is None:
        raise invalid("The table does not have the specified index: " + name)
    return Target(table, index)


def _clause_path(clause: tuple[Any, ...]) -> tuple[Any, ...] | None:
    if clause[0] == "cmp":
        return clause[2]
    if clause[0] == "between":
        return clause[1]
    if clause[0] == "fn" and clause[1] == "begins_with":
        return clause[2][0]
    return None


def top_name(path: tuple[Any, ...] | None) -> str | None:
    """The attribute a plain one-step path names, or None for anything deeper."""
    if path is None or path[0] != "path" or len(path[1]) != 1 or path[1][0][0] != "name":
        return None
    return path[1][0][1]


def flatten(node: tuple[Any, ...]) -> list[tuple[Any, ...]]:
    if node[0] == "and":
        return flatten(node[1]) + flatten(node[2])
    return [node]


def python_value(value: Item, kind: str) -> Any:
    """A DynamoDB value of a key's kind as the Python value the typed column holds."""
    body = next(iter(value.values()))
    if kind == "S":
        return body
    if kind == "N":
        return types.decode_number(body)
    return types.decode_blob(body)


def _bound(node: tuple[Any, ...], names: Names, kind: str) -> Any:
    value = evaluate.evaluate_operand(node, {}, names)
    if value is None or next(iter(value)) != kind:
        raise invalid("Condition parameter type does not match schema type")
    return python_value(value, kind)


def key_condition(
    node: tuple[Any, ...], target: Target, names: Names, attributes: dict[str, str]
) -> tuple[Item, tuple[Any, ...] | None]:
    """Splits a key condition into the partition value and the one sort condition. Only an
    equality on the partition key, and at most one condition on the sort key, are allowed."""
    hash_value: Item | None = None
    sort: tuple[Any, ...] | None = None
    for clause in flatten(node):
        name = top_name(_clause_path(clause))
        if clause[0] == "cmp" and clause[1] == "=" and name == target.hash_name:
            if hash_value is not None:
                raise invalid("Query key condition not supported")
            hash_value = evaluate.evaluate_operand(clause[3], {}, names)
            # A value that names an attribute, or one that is missing, is no key value.
            if hash_value is None:
                raise invalid("Query condition missed key schema element")
            continue
        if name is None or name != target.range_name or sort is not None:
            raise invalid("Query key condition not supported")
        sort = clause
    if hash_value is None:
        raise invalid("Query condition missed key schema element")
    if next(iter(hash_value)) != attributes[target.hash_name]:
        raise invalid("Condition parameter type does not match schema type")
    return hash_value, sort


def sort_filter(
    sort: tuple[Any, ...], entity: Any, names: Names, kind: str
) -> list[ColumnElement[bool]]:
    """The SQL form of the sort condition, on the typed sort column of the right kind."""
    column = getattr(entity, TYPED[kind])
    if sort[0] == "cmp":
        if sort[1] not in COMPARE_OPS:
            raise invalid("Query key condition not supported")
        value = _bound(sort[3], names, kind)
        return [
            {
                "=": column == value,
                "<": column < value,
                "<=": column <= value,
                ">": column > value,
                ">=": column >= value,
            }[sort[1]]
        ]
    if sort[0] == "between":
        # Two comparisons, not BETWEEN: Postgres refuses COLLATE inside BETWEEN on a text key.
        low, high = _bound(sort[2], names, kind), _bound(sort[3], names, kind)
        return [column >= low, column <= high]
    # The last kind left is begins_with: key_condition keeps no other function (_clause_path).
    prefix = _bound(sort[2][1], names, kind)
    if kind == "S":
        return [column.startswith(prefix, autoescape=True)]
    if kind == "B":
        return [func.substring(column, 1, len(prefix)) == prefix]
    raise invalid("Query key condition not supported for this key type")


def _start_check(target: Target, start: Item, table: DynamoTable) -> None:
    """The start key must hold exactly the table's key, and the index's key for an index."""
    base = set(keys.key_names(table)) - {None}
    wanted = base if target.index is None else base | {target.hash_name}
    if target.index is not None and target.range_name:
        wanted.add(target.range_name)
    if set(start) != wanted:
        raise invalid("The provided starting key is invalid")


def order_and_start(
    target: Target, attributes: dict[str, str], start: Item | None, scan: bool
) -> tuple[list[str], list[Any] | None]:
    """The columns a page is ordered by, and the values of the start position in them.

    A table is ordered by its sort key then its key text; an index by its own sort key then the
    base key, so two index rows with one index key still have an order. A Scan orders by the
    partition first, so it walks the whole key space."""
    table = target.table
    base_hash, base_range = keys.key_names(table)
    if start is not None:
        _start_check(target, start, table)
    if target.index is None:
        kind = attributes.get(base_range) if base_range else None
        if scan:
            order = ["hk", "rk_key"]
        else:
            order = ([TYPED[kind]] if kind else []) + ["rk_key"]
        if start is None:
            return order, None
        base_key = keys.parts_of(table, {k: start[k] for k in (base_hash, base_range) if k})
        values = [base_key.hk_text] if scan else []
        if kind and base_range and not scan:
            values.append(python_value(start[base_range], kind))
        values.append(base_key.rk_key)
        return order, values
    index_kind = attributes.get(target.range_name) if target.range_name else None
    if scan:
        order = ["hk", "base_hk", "base_rk_key"]
    else:
        order = ([TYPED[index_kind]] if index_kind else []) + ["base_hk", "base_rk_key"]
    if start is None:
        return order, None
    base_key = keys.parts_of(table, {k: start[k] for k in (base_hash, base_range) if k})
    range_name = target.range_name
    values = [types.key_text(start[target.hash_name])] if scan else []
    if index_kind and range_name and not scan:
        values.append(python_value(start[range_name], index_kind))
    values += [base_key.hk_text, base_key.rk_key]
    return order, values


def row_of(target: Target, row: Any) -> Row:
    """A stored row as a page returns it, with the key a LastEvaluatedKey would hold."""
    if target.index is None:
        parts = keys.parts_from_item(target.table, row.attrs)
        return Row(row.attrs, parts.attrs(keys.key_names(target.table)), row.size)
    item = row.projected
    names = {name for name in keys.key_names(target.table) if name} | set(
        keys.index_names(target.index)
    )
    key = {name: item[name] for name in names if name in item}
    return Row(item, key, types.item_size(item))


async def page(
    ask: Ask,
    target: Target,
    where: list[ColumnElement[bool]],
    order: list[str],
    values: list[Any] | None,
    forward: bool,
    limit: int,
) -> tuple[list[Row], bool]:
    """Reads the rows of one page. Returns them, and whether more may follow."""
    entity = target.entity
    base = (
        [entity.table_id == target.table.id]
        if target.index is None
        else [entity.index_id == target.index.id]
    )
    statement = select(entity).where(*base, *where)
    if values is not None:
        columns = [getattr(entity, name) for name in order]
        if len(columns) == 1:
            statement = statement.where(
                columns[0] > values[0] if forward else columns[0] < values[0]
            )
        else:
            left, right = tuple_(*columns), tuple_(*values)
            statement = statement.where(left > right if forward else left < right)
    statement = statement.order_by(
        *[
            getattr(entity, name).asc() if forward else getattr(entity, name).desc()
            for name in order
        ]
    )
    fetch = min(limit, MAX_PAGE_ROWS)
    rows = [
        row_of(target, found)
        for found in (await ask.session.execute(statement.limit(fetch))).scalars()
    ]
    out: list[Row] = []
    total = 0
    for row in rows:
        if out and total + row.size > PAGE_BYTES:
            return out, True
        out.append(row)
        total += row.size
    return out, len(rows) == fetch


def filter_node(params: Params, names: Names, key_names: set[str], query: bool) -> Any:
    """FilterExpression, or the legacy QueryFilter or ScanFilter. It may not test a key."""
    text = text_param(params, "FilterExpression", low=1, high=4096)
    legacy_key = "QueryFilter" if query else "ScanFilter"
    if text is not None and params.get(legacy_key) is not None:
        raise invalid(
            "Can not use both expression and non-expression parameters in the same request"
        )
    node = (
        expr.condition(text, names) if text is not None else legacy.scan_filter(params, legacy_key)
    )
    if node is not None:
        for path in _paths_in(node):
            name = path[1][0][1] if path[1] and path[1][0][0] == "name" else None
            if name is not None and name in key_names:
                raise invalid(
                    "Filter Expression can only contain non-primary key attributes: "
                    f"Primary key attribute: {name}"
                )
    return node


def _paths_in(node: Any) -> list[tuple[Any, ...]]:
    """Every attribute path inside a tree, however deep."""
    if isinstance(node, list):
        return [path for item in node for path in _paths_in(item)]
    if not isinstance(node, tuple) or not node:
        return []
    if node[0] == "path":
        return [node]
    return [path for child in node[1:] for path in _paths_in(child)]


def _view(params: Params, names: Names, target: Target) -> tuple[str, list[Any] | None]:
    select_mode = params.get(
        "Select", "ALL_PROJECTED_ATTRIBUTES" if target.index else "ALL_ATTRIBUTES"
    )
    if select_mode not in SELECTS:
        raise invalid("Invalid Select value")
    paths = projection_paths(params, names)
    if select_mode == "SPECIFIC_ATTRIBUTES" and paths is None:
        raise invalid(
            "Must specify the AttributesToGet or ProjectionExpression when choosing "
            "to get SPECIFIC_ATTRIBUTES"
        )
    if select_mode == "COUNT" and paths is not None:
        raise invalid("Cannot specify the AttributesToGet when choosing to get COUNT")
    if select_mode == "ALL_PROJECTED_ATTRIBUTES" and target.index is None:
        raise invalid("ALL_PROJECTED_ATTRIBUTES can be used only when Querying using an index")
    return select_mode, paths


def _answer(
    rows: list[Row], node: Any, names: Names, view: tuple[str, list[Any] | None], more: bool
) -> Body:
    select_mode, paths = view
    matched: list[Item] = []
    for row in rows:
        if node is None or evaluate.evaluate(node, row.item, names):
            matched.append(row.item)
    body: Body = {"Count": len(matched), "ScannedCount": len(rows)}
    if select_mode != "COUNT":
        shown = [evaluate.project(item, paths) if paths is not None else item for item in matched]
        body["Items"] = shown
    if more and rows:
        body["LastEvaluatedKey"] = rows[-1].key
    return body


def _cost(ask: Ask, table: DynamoTable, rows: list[Row], consistent: bool) -> Body | None:
    size = sum(row.size for row in rows)
    return consumed(
        ask, table, read_units(size, consistent), ask.params.get("ReturnConsumedCapacity")
    )


def _limit(params: Params) -> int:
    limit = int_param(params, "Limit", 1, 2_147_483_647)
    return DEFAULT_LIMIT if limit is None else limit


def _start(params: Params) -> Item | None:
    return object_param(params, "ExclusiveStartKey")


async def query(ask: Ask) -> Body:
    params = ask.params
    table = await table_named(
        ask, text_param(params, "TableName", required=True, low=1, high=1024) or ""
    )
    target = await target_of(ask, table)
    names = names_of(params)
    attributes = keys.attribute_types(table.attribute_definitions)
    consistent = bool(params.get("ConsistentRead"))
    if target.index is not None and consistent:
        raise invalid("Consistent reads are not supported on global secondary indexes")
    forward = params.get("ScanIndexForward", True)
    if not isinstance(forward, bool):
        raise invalid("ScanIndexForward must be a boolean")
    node = _key_node(params, names)
    hash_value, sort = key_condition(node, target, names, attributes)
    entity = target.entity
    base_where = [entity.hk == types.key_text(hash_value)]
    # A sort condition is only kept for a range key, so its kind is known here.
    if sort is not None:
        base_where += sort_filter(sort, entity, names, attributes[str(target.range_name)])
    start = _start(params)
    order, values = order_and_start(target, attributes, start, scan=False)
    rows, more = await page(ask, target, base_where, order, values, forward, _limit(params))
    key_names = {name for name in keys.key_names(table) if name}
    filters = filter_node(params, names, key_names, query=True)
    view = _view(params, names, target)
    body = _answer(rows, filters, names, view, more)
    names.check_all_used()
    cost = _cost(ask, table, rows, consistent)
    if cost is not None:
        body["ConsumedCapacity"] = cost
    return body


def _key_node(params: Params, names: Names) -> tuple[Any, ...]:
    text = text_param(params, "KeyConditionExpression", low=1, high=4096)
    old = legacy.key_conditions(params)
    if text is not None and old is not None:
        raise invalid(
            "Can not use both expression and non-expression parameters in the same request"
        )
    if text is not None:
        return expr.key_condition(text, names)
    if old is None:
        raise invalid(
            "Either the KeyConditions or the KeyConditionExpression parameter must be "
            "specified in the request."
        )
    return old


async def scan(ask: Ask) -> Body:
    params = ask.params
    table = await table_named(
        ask, text_param(params, "TableName", required=True, low=1, high=1024) or ""
    )
    target = await target_of(ask, table)
    names = names_of(params)
    attributes = keys.attribute_types(table.attribute_definitions)
    consistent = bool(params.get("ConsistentRead"))
    if target.index is not None and consistent:
        raise invalid("Consistent reads are not supported on global secondary indexes")
    where = _segment(params, target.entity)
    start = _start(params)
    order, values = order_and_start(target, attributes, start, scan=True)
    rows, more = await page(ask, target, where, order, values, True, _limit(params))
    filters = filter_node(
        params, names, {name for name in keys.key_names(table) if name}, query=False
    )
    view = _view(params, names, target)
    body = _answer(rows, filters, names, view, more)
    names.check_all_used()
    cost = _cost(ask, table, rows, consistent)
    if cost is not None:
        body["ConsumedCapacity"] = cost
    return body


def _segment(params: Params, entity: Any) -> list[ColumnElement[bool]]:
    """A parallel scan's share: the rows whose partition hashes into the segment. The hash is
    Postgres's, so every call of one scan splits the keys the same way."""
    total = int_param(params, "TotalSegments", 1, 1_000_000)
    segment = int_param(params, "Segment", 0, 999_999)
    if (total is None) != (segment is None):
        raise invalid("The Segment and TotalSegments parameters must be given together")
    if total is None or segment is None:
        return []
    if segment >= total:
        raise invalid("The Segment parameter must be less than TotalSegments")
    bucket = (func.hashtext(entity.hk) % total + total) % total
    return [bucket == segment]
