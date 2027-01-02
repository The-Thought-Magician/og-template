"""Runs a parsed SELECT over one table, with limits on rows read, time and bytes returned.

The scan follows the primary key, so a page token is the last key read, sealed with the server's
secret. A condition is checked against the column types before the scan starts, so a value that
cannot be in its column is refused, not compared.
"""

import asyncio
import json
from collections.abc import AsyncIterator
from datetime import datetime
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.cloud import secret_store
from app.cloud.call import Refused
from app.cloud.data.oracle_parse import parse
from app.cloud.data.oracle_rows import columns_of
from app.cloud.data.oracle_shape import check_value, invalid
from app.cloud.data.oracle_sql import (
    ColumnDef,
    Compare,
    CreateIndex,
    CreateTable,
    DropIndex,
    DropTable,
    Field,
    InList,
    IsNull,
    Literal,
    Logic,
    Not,
    Select,
    SqlError,
    Var,
    operation_of,
)
from app.cloud.data.settings_oracle import NosqlSettings
from app.cloud.data.tables_oracle import NosqlRow, NosqlTable

PAGE_CLOUD = "oracle-nosql"
OPS = {
    "=": lambda a, b: a == b,
    "<>": lambda a, b: a != b,
    "<": lambda a, b: a < b,
    "<=": lambda a, b: a <= b,
    ">": lambda a, b: a > b,
    ">=": lambda a, b: a >= b,
}


def _too_big(message: str) -> Refused:
    return Refused("RequestSizeLimitExceeded", message, 413)


def check_select(
    table: NosqlTable, statement: Select, variables: dict[str, Any]
) -> dict[str, ColumnDef]:
    """Refuses any name the table does not have, any value its column cannot hold, and any order
    that is not a prefix of the primary key. Returns the columns, for the scan."""
    if statement.offset:
        raise invalid("OFFSET is not built; read the next page with its token instead.")
    columns = columns_of(table)
    used = _fields(statement.where)
    for name in [*(statement.fields or ()), *used, *(n for n, _ in statement.order)]:
        if name not in columns:
            raise invalid(f"The table has no column named {name}.")
    primary = table.schema.get("primary", [])
    order = [n for n, _ in statement.order]
    if order != primary[: len(order)]:
        raise invalid("ORDER BY must name the primary key columns, from the first one.")
    if any(desc for _, desc in statement.order):
        raise invalid("Descending order is not built; the scan runs in key order.")
    _check_literals(statement.where, columns, variables)
    return columns


def _fields(expr: Any) -> set[str]:
    if expr is None:
        return set()
    if isinstance(expr, Logic):
        return set().union(*(_fields(item) for item in expr.items))
    if isinstance(expr, Not):
        return _fields(expr.item)
    if isinstance(expr, Compare):
        return {o.name for o in (expr.left, expr.right) if isinstance(o, Field)}
    return {expr.name}


def _check_literals(expr: Any, columns: dict[str, ColumnDef], variables: dict[str, Any]) -> None:
    if isinstance(expr, Logic):
        for item in expr.items:
            _check_literals(item, columns, variables)
    elif isinstance(expr, Not):
        _check_literals(expr.item, columns, variables)
    elif isinstance(expr, Compare):
        field = expr.left if isinstance(expr.left, Field) else expr.right
        other = expr.right if field is expr.left else expr.left
        if not isinstance(field, Field) or not isinstance(other, Literal | Var):
            raise invalid("A comparison needs a column on one side and a value on the other.")
        if isinstance(other, Literal):
            check_value(columns[field.name].type, other.value)
        else:
            if other.name not in variables:
                raise invalid(f"The variable ${other.name} has no value.")
            # A bound value is checked like a literal, or the comparison could fail on its type.
            check_value(columns[field.name].type, variables[other.name])
    elif isinstance(expr, InList):
        for value in expr.values:
            check_value(columns[expr.name].type, value)


def _operand(node: Any, row: dict[str, Any], variables: dict[str, Any]) -> Any:
    if isinstance(node, Field):
        return row.get(node.name)
    if isinstance(node, Literal):
        return node.value
    return variables.get(node.name)


def matches(expr: Any, row: dict[str, Any], variables: dict[str, Any]) -> bool:
    """SQL's rule: a comparison with a null is false, and a boolean only compares with a boolean."""
    if expr is None:
        return True
    if isinstance(expr, Logic):
        results = (matches(item, row, variables) for item in expr.items)
        return all(results) if expr.op == "AND" else any(results)
    if isinstance(expr, Not):
        return not matches(expr.item, row, variables)
    if isinstance(expr, IsNull):
        return (row.get(expr.name) is not None) if expr.negated else row.get(expr.name) is None
    if isinstance(expr, InList):
        value = row.get(expr.name)
        if value is None:
            return False
        return (value not in expr.values) if expr.negated else value in expr.values
    left = _operand(expr.left, row, variables)
    right = _operand(expr.right, row, variables)
    if left is None or right is None or isinstance(left, bool) != isinstance(right, bool):
        return False
    return OPS[expr.op](left, right)


def _variables(raw: dict[str, Any]) -> dict[str, Any]:
    """Accepts a variable as `$name` or `name`, and names it without the `$`."""
    return {name.lstrip("$"): value for name, value in raw.items()}


def parse_query(text: str, raw_variables: dict[str, Any] | None) -> tuple[Select, dict[str, Any]]:
    """Parses the statement and names its variables. Not confirmed: the variable name form."""
    statement = parse(text)
    if not isinstance(statement, Select):
        raise invalid("A query must be a SELECT statement.")
    if raw_variables is not None and not isinstance(raw_variables, dict):
        raise invalid("The variables must be a JSON object of names to values.")
    return statement, _variables(raw_variables or {})


def page_token(server: str, digest: str, after: str) -> str:
    return secret_store.seal_page(server, PAGE_CLOUD, digest, {"after": after})


def open_token(server: str, digest: str, token: str | None) -> str | None:
    if token is None:
        return None
    try:
        return secret_store.open_page(server, token, PAGE_CLOUD, digest)["after"]
    except secret_store.PageError:
        raise invalid("The page token is not valid for this query.") from None


async def scan(
    session: AsyncSession, table: NosqlTable, after: str | None, now: datetime
) -> AsyncIterator[NosqlRow]:
    """The live rows of the table in key order, after the given key."""
    where = [NosqlRow.table_id == table.id]
    if after is not None:
        where.append(NosqlRow.pkey > after)
    stream = await session.stream_scalars(select(NosqlRow).where(*where).order_by(NosqlRow.pkey))
    async for row in stream:
        if row.expires_at is None or row.expires_at > now:
            yield row


async def run(
    session: AsyncSession,
    table: NosqlTable,
    statement: Select,
    variables: dict[str, Any],
    server: str,
    limits: NosqlSettings,
    now: datetime,
    page: str | None,
    limit: int,
    max_bytes: int,
    seconds: float,
    token_digest: str,
) -> tuple[list[dict[str, Any]], str | None, int]:
    """One page of results, the next token if more may follow, and the rows read. `server` is the
    server's secret, which seals the page token."""
    check_select(table, statement, variables)
    after = open_token(server, token_digest, page)
    budget = min(max_bytes, limits.oracle_nosql_query_bytes)
    items: list[dict[str, Any]] = []
    read = used = 0
    last = None
    try:
        async with asyncio.timeout(min(seconds, limits.oracle_nosql_query_seconds)):
            async for row in scan(session, table, after, now):
                read += 1
                if read > limits.oracle_nosql_query_rows:
                    raise Refused(
                        "RequestSizeLimitExceeded",
                        "The query reads more rows than its limit. Add a condition on the key.",
                        413,
                    )
                last = row.pkey
                if not matches(statement.where, row.value, variables):
                    continue
                item = row.value if statement.fields is None else {
                    name: row.value.get(name) for name in statement.fields
                }  # fmt: skip
                used += len(json.dumps(item))
                if used > budget:
                    raise _too_big(
                        "The query returns more bytes than its limit. Ask for fewer columns."
                    )
                items.append(item)
                if len(items) >= limit or (statement.limit and len(items) >= statement.limit):
                    break
    except TimeoutError:
        raise Refused(
            "RequestTimeout",
            "The query ran past its time limit. Add a condition on the key, or ask for fewer rows.",
            408,
        ) from None
    more = len(items) >= limit and not (statement.limit and len(items) >= statement.limit)
    token = page_token(server, token_digest, last) if more and last else None
    return items, token, read


def summary(text: str) -> dict[str, Any]:
    """What the statement would do, for the summarize call. A statement that cannot be read gets
    its plain sentence as the syntax error."""
    try:
        statement = parse(text)
    except SqlError as error:
        return {"operation": None, "syntaxError": str(error)}
    body: dict[str, Any] = {"operation": operation_of(statement)}
    if isinstance(statement, Select):
        body["tableName"] = statement.table
    if isinstance(statement, CreateTable | DropTable):
        body["tableName"] = statement.name
        body["isIfNotExists"] = getattr(statement, "if_not_exists", False)
        body["isIfExists"] = getattr(statement, "if_exists", False)
    if isinstance(statement, CreateIndex | DropIndex):
        body["indexName"] = statement.name
        body["tableName"] = statement.table
    return body


def prepared(text: str) -> dict[str, Any]:
    """A plan that says what a scan reads. Its layout is ours, not the cloud's."""
    statement, _ = parse_query(text, None)
    return {
        "statement": text,
        "queryPlan": {"table": statement.table, "scan": "primary key order"},
    }
