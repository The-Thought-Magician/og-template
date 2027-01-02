"""Bigtable's SQL calls, PrepareQuery and ExecuteQuery, over the tables and logical views of an
instance.

A query is parsed by google_sql_parse and run by google_sql_eval; this module finds the table or the
logical view it names, reads the rows within the limits of the server, and answers the proto format
of google_sql_wire. A logical view is a saved SELECT whose rows are read by another query; it runs
with the rights of the key that may use its name (definer rights), and its own tables are not
checked
again at read time. A prepared query is its text and its parameter types, kept in an opaque token
that expires after an hour.

Not built here: ORDER BY, GROUP BY, joins, subqueries, functions other than TIMESTAMP constructors,
history arguments (with_history, before, after, latest_n), and resuming a query over a logical view.
Each is refused with a plain sentence, see google_sql_parse.
"""

import base64
import binascii
import json
from dataclasses import dataclass
from datetime import UTC, timedelta
from typing import Any

from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.cloud.call import Call, Refused
from app.cloud.data import google_bt_agg as agg
from app.cloud.data import google_bt_cells as cells_db
from app.cloud.data import google_names as n
from app.cloud.data import google_sql_eval as ev
from app.cloud.data import google_sql_wire as wire
from app.cloud.data.google_bt_numbers import whole
from app.cloud.data.google_names import Scope, instance_parts
from app.cloud.data.google_sql_parse import Item, Query, parse
from app.cloud.data.settings_google import load as load_settings
from app.cloud.data.tables_google import BigtableCell, BigtableTable, BigtableView

PREPARED = b"BTQ1:"
PREPARED_HOURS = 1
MAX_DEPTH = 4


@dataclass
class Plan:
    """A checked query: its tree, its parameters, its output columns, and its source."""

    query: Query
    env: ev.Env
    columns: list[tuple[str, str]]
    table: BigtableTable | None = None
    inner: "Plan | None" = None


def _bad(message: str) -> Refused:
    return Refused("INVALID_ARGUMENT", message, 400)


def _uses_params(node: Any) -> bool:
    """Whether a query, an item, or any expression in them, names a parameter."""
    if isinstance(node, Query):
        return any(_uses_params(part) for part in (node.items, node.as_of, node.where, node.limit))
    if isinstance(node, Item):
        return _uses_params(node.expr)
    if isinstance(node, tuple):
        if node and node[0] == "param":
            return True
        return any(_uses_params(child) for child in node)
    return False


def _default_name(expr: tuple, index: int, as_view: bool) -> str:
    if expr[0] == "key":
        return "_key"
    if expr[0] == "ident":
        return expr[1]
    if as_view:
        raise _bad("Name each column of a logical view with AS.")
    if expr[0] == "cell":
        return f"{expr[1]}.{expr[2].decode('utf-8', 'replace')}"
    return f"column{index}"


async def compile_plan(
    session: AsyncSession,
    caller: Scope,
    instance_id: int,
    query: Query,
    env: ev.Env,
    depth: int,
    as_view: bool,
    strict: bool = False,
) -> Plan:
    """Finds the source of a query and checks its names and kinds, before any row is read.

    The key's prefix is checked on the name the caller gives, and on every name a view is made of
    when the view is created (`strict`). A read checks only the name it is given (definer rights:
    a view reads its own tables whatever prefix the reader has).
    """
    if depth > MAX_DEPTH:
        raise _bad("A logical view may name another view at most 4 levels down.")
    if as_view and _uses_params(query):
        raise _bad("A logical view takes no parameters on this server.")
    if depth == 0 or strict:
        n.allowed(caller.bigtable_prefix, query.source)
    table = await session.scalar(
        select(BigtableTable).where(
            BigtableTable.instance_id == instance_id,
            BigtableTable.table_id == query.source,
            BigtableTable.deleted_at.is_(None),
        )
    )
    inner: Plan | None = None
    view_kinds: dict[str, str] | None = None
    if table is None:
        view = await session.scalar(
            select(BigtableView).where(
                BigtableView.instance_id == instance_id,
                BigtableView.kind == "logical",
                BigtableView.view_id == query.source,
            )
        )
        if view is None:
            raise n.missing(f"Table or logical view {query.source} is not found.")
        inner_query = parse(str(view.body.get("query", "")))
        inner = await compile_plan(
            session, caller, instance_id, inner_query, ev.Env(), depth + 1, True, strict
        )
        view_kinds = dict(inner.columns)
        if query.as_of is not None:
            raise _bad("as_of reads a table, not a logical view.")
    columns: list[tuple[str, str]] = []
    aggregates = frozenset(
        name
        for name, spec in (table.column_families if table is not None else {}).items()
        if agg.aggregate_kind(spec) is not None
    )
    for index, item in enumerate(query.items):
        kind = ev.static_kind(item.expr, env, view_kinds, aggregates)
        columns.append((item.alias or _default_name(item.expr, index, as_view), kind))
    names = [name for name, _ in columns]
    if len(set(names)) != len(names):
        raise _bad("Two columns of the query have the same name.")
    _check_bounds(query, env)
    return Plan(query, env, columns, table, inner)


def _kind_of(expr: tuple, env: ev.Env) -> str | None:
    """The kind of a literal or a declared parameter, or None when the parameter is not declared."""
    if expr[0] == "lit":
        return expr[1]
    return env.kinds.get(expr[1])


def _check_bounds(query: Query, env: ev.Env) -> None:
    """as_of is a TIMESTAMP and LIMIT an INT64, when their kinds are known before a read."""
    if query.as_of is not None and _kind_of(query.as_of, env) not in (ev.TIMESTAMP, None):
        raise _bad("as_of is a TIMESTAMP.")
    if query.limit is not None and _kind_of(query.limit, env) not in (ev.INT64, None):
        raise _bad("LIMIT is an integer.")


def _bound(expr: tuple | None, env: ev.Env) -> Any:
    if expr is None:
        return None
    kind, value = ev.evaluate(expr, ev.NamedRow(), env)
    return (kind, value)


async def _table_rows(
    session: AsyncSession,
    table: BigtableTable,
    after: bytes | None,
    as_of: int | None,
    now: int,
    scan_limit: int,
) -> list[ev.CellRow]:
    """The rows of a table, each with its latest visible cell of every column, in key order."""
    stmt = select(BigtableCell).where(BigtableCell.table_id == table.id)
    if after is not None:
        stmt = stmt.where(BigtableCell.row_key > after)
    stmt = stmt.order_by(BigtableCell.row_key)
    rows: list[ev.CellRow] = []
    group_key: bytes | None = None
    group: list[Any] = []
    scanned = 0
    result = await session.stream_scalars(stmt)
    async for cell_row in result:
        scanned += 1
        if scanned > scan_limit:
            raise Refused(
                "RESOURCE_EXHAUSTED",
                "The query reads more cells than this server allows in one call. Narrow it.",
                429,
            )
        if group_key is not None and cell_row.row_key != group_key:
            _keep(rows, _cell_row(table, group_key, group, now, as_of))
            group = []
        group_key = cell_row.row_key
        group.append(cells_db.to_cell(cell_row))
    if group_key is not None:
        _keep(rows, _cell_row(table, group_key, group, now, as_of))
    return rows


def _keep(rows: list[ev.CellRow], row: ev.CellRow) -> None:
    """A row with no visible cell does not exist for a query, as it does not for a read."""
    if row.cells:
        rows.append(row)


def _cell_row(
    table: BigtableTable, key: bytes, cells: list[Any], now: int, as_of: int | None
) -> ev.CellRow:
    latest: dict[tuple[str, bytes], tuple[int, bytes]] = {}
    for cell in cells_db.shown(table, cells, now):
        if as_of is not None and cell.ts > as_of:
            continue
        known = latest.get((cell.family, cell.qualifier))
        if known is None or cell.ts > known[0]:
            latest[(cell.family, cell.qualifier)] = (cell.ts, cell.value)
    families = table.column_families
    typed: dict[tuple[str, bytes], tuple[str, Any]] = {}
    for column, (_, value) in latest.items():
        # An aggregate family reads as its Int64 state, as the official clients see it.
        if agg.aggregate_kind(families.get(column[0])) is not None and len(value) == 8:
            typed[column] = (ev.INT64, int.from_bytes(value, "big", signed=True))
        else:
            typed[column] = (ev.BYTES, value)
    return ev.CellRow(key, typed)


async def run(
    call: Call,
    plan: Plan,
    after: bytes | None,
    scan_limit: int,
    row_limit: int,
) -> list[tuple[bytes | None, list[tuple[str, Any]]]]:
    """The output rows of a plan, each with the key of its source row (None over a view)."""
    query, env = plan.query, plan.env
    as_of = _bound(query.as_of, env)
    limit = _bound(query.limit, env)
    if as_of is not None and (as_of[0] != ev.TIMESTAMP or as_of[1] is None):
        raise _bad("as_of is a TIMESTAMP.")
    if limit is not None and (limit[0] != ev.INT64 or limit[1] is None or limit[1] < 0):
        raise _bad("LIMIT is a whole number of rows, zero or more.")
    sources: list[Any]
    if plan.table is not None:
        sources = await _table_rows(
            call.session,
            plan.table,
            after,
            as_of[1] if as_of else None,
            cells_db.micros(call.now),
            scan_limit,
        )
    else:
        inner = plan.inner
        if inner is None:
            raise _bad("The query has no source.")
        if after is not None:
            raise Refused(
                "UNIMPLEMENTED",
                "Resuming a query over a logical view is not built on this server.",
                501,
            )
        if as_of is not None:
            raise _bad("as_of reads a table, not a logical view.")
        inner_rows = await run(call, inner, None, scan_limit, row_limit)
        names = [name for name, _ in inner.columns]
        sources = [ev.NamedRow(dict(zip(names, values, strict=True))) for _, values in inner_rows]
    out: list[tuple[bytes | None, list[tuple[str, Any]]]] = []
    for row in sources:
        if not ev.keeps(query.where, row, env):
            continue
        if limit is not None and len(out) >= limit[1]:
            break
        values = [ev.evaluate(item.expr, row, env) for item in query.items]
        key = row.key if isinstance(row, ev.CellRow) else None
        out.append((key, values))
        if len(out) > row_limit:
            raise Refused(
                "RESOURCE_EXHAUSTED",
                "The query returns more rows than this server allows in one call. "
                "Add a LIMIT or narrow the WHERE.",
                429,
            )
    return out


async def _time_limit(session: AsyncSession) -> None:
    ms = int(load_settings().google_data_time_limit * 1000)
    await session.execute(text(f"SET LOCAL statement_timeout = {ms}"))


def _valid_until(now: Any) -> str:
    return (now + timedelta(hours=PREPARED_HOURS)).astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


async def prepare_query(call: Call, caller: Scope, request: dict[str, Any]) -> dict[str, Any]:
    """Checks a query and its parameter types, and gives the token to run it with."""
    project, instance_id = instance_parts(request.get("instanceName", ""))
    instance = await cells_db.instance_row(call.session, project, instance_id)
    query_text = str(request.get("query") or "")
    kinds = {
        name: ev.kind_of_type(kind) for name, kind in (request.get("paramTypes") or {}).items()
    }
    plan = await compile_plan(
        call.session, caller, instance.id, parse(query_text), ev.Env(kinds=kinds), 0, False
    )
    body = {
        "i": request["instanceName"],
        "q": query_text,
        "t": kinds,
        "v": cells_db.micros(call.now) + PREPARED_HOURS * 3_600 * 1_000_000,
    }
    token = PREPARED + base64.b64encode(json.dumps(body, sort_keys=True).encode())
    return {
        "metadata": wire.schema_json(plan.columns),
        "preparedQuery": base64.b64encode(token).decode(),
        "validUntil": _valid_until(call.now),
    }


def _open_prepared(token_text: str, instance_name: str, now: Any) -> tuple[str, dict[str, str]]:
    try:
        raw = base64.b64decode(token_text, validate=True)
    except (binascii.Error, ValueError):
        raise _bad("The prepared query token is not valid.") from None
    if not raw.startswith(PREPARED):
        raise _bad("The prepared query token is not valid.")
    try:
        body = json.loads(base64.b64decode(raw[len(PREPARED) :], validate=True))
    except ValueError:
        raise _bad("The prepared query token is not valid.") from None
    if not isinstance(body, dict):
        raise _bad("The prepared query token is not valid.")
    if body.get("i") != instance_name:
        raise _bad("The prepared query is for another instance.")
    if cells_db.micros(now) > whole(body.get("v", 0), "v"):
        raise Refused(
            "FAILED_PRECONDITION", "The prepared query has expired; prepare it again.", 400
        )
    return str(body["q"]), dict(body["t"])


def _bind(values: dict[str, Any], declared: dict[str, str] | None) -> ev.Env:
    """The parameter values of one call, checked against the declared types of a prepared query."""
    bound = {name: ev.value_from_json(value) for name, value in values.items()}
    if declared is None:
        return ev.Env(kinds={name: kind for name, (kind, _) in bound.items()}, values=bound)
    for name, kind in declared.items():
        if name not in bound:
            raise _bad(f"The parameter @{name} has no value.")
        if bound[name][0] not in (kind, ev.NULL):
            raise _bad(f"The parameter @{name} is not a {kind}.")
    if set(bound) - set(declared):
        raise _bad("A parameter has no declared type in the prepared query.")
    return ev.Env(kinds=dict(declared), values=bound)


async def execute_query(call: Call, caller: Scope, request: dict[str, Any]) -> list[dict[str, Any]]:
    """Runs a prepared query (or a query text) and answers the schema, then the rows in batches."""
    instance_name = request.get("instanceName", "")
    project, instance_id = instance_parts(instance_name)
    instance = await cells_db.instance_row(call.session, project, instance_id)
    declared: dict[str, str] | None = None
    if request.get("preparedQuery"):
        query_text, declared = _open_prepared(request["preparedQuery"], instance_name, call.now)
    else:
        query_text = str(request.get("query") or "")
    env = _bind(request.get("params") or {}, declared)
    plan = await compile_plan(call.session, caller, instance.id, parse(query_text), env, 0, False)
    after = _resume(request.get("resumeToken") or "", plan)
    await _time_limit(call.session)
    settings = load_settings()
    rows = await run(
        call, plan, after, settings.google_data_scan_limit, settings.google_sql_row_limit
    )
    # PrepareQuery already gave the metadata of a prepared query, and the official client refuses a
    # second copy in the stream.
    messages: list[dict[str, Any]] = []
    if declared is None:
        messages.append({"metadata": wire.schema_json(plan.columns)})
    for batch, token in _batches(rows):
        messages.append({"results": wire.partial_json(batch, token)})
    return messages


def _resume(token_text: str, plan: Plan) -> bytes | None:
    if not token_text:
        return None
    try:
        token = base64.b64decode(token_text, validate=True)
    except (binascii.Error, ValueError):
        raise _bad("The resume token is not valid.") from None
    if token == b"end":
        raise Refused(
            "UNIMPLEMENTED", "Resuming after the end of a result is not built on this server.", 501
        )
    if plan.table is None:
        raise Refused(
            "UNIMPLEMENTED",
            "Resuming a query over a logical view is not built on this server.",
            501,
        )
    try:
        return wire.parse_resume(token)
    except ValueError:
        raise _bad("The resume token is not valid.") from None


def _batches(
    rows: list[tuple[bytes | None, list[tuple[str, Any]]]],
) -> list[tuple[list[list[tuple[str, Any]]], bytes]]:
    """Whole rows in batches of about 1 MB, each with the token that resumes after its last row."""
    out: list[tuple[list[list[tuple[str, Any]]], bytes]] = []
    batch: list[list[tuple[str, Any]]] = []
    size = 0
    last_key: bytes | None = None
    for key, values in rows:
        row_size = wire.row_size(values)
        if batch and size + row_size > wire.MAX_BATCH_BYTES:
            out.append((batch, _token(last_key)))
            batch, size = [], 0
        batch.append(values)
        size += row_size
        last_key = key if key is not None else last_key
    if batch:
        out.append((batch, _token(last_key)))
    return out


def _token(last_key: bytes | None) -> bytes:
    """A non-empty token, so that the client releases the batch. Over a view it names no key."""
    return wire.resume_token(last_key) if last_key is not None else b"end"
