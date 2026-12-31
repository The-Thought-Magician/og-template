"""Filters, search and sort of a table: the operators each kind takes, and what each compiles to.

Every value is checked first, by its kind, so only stored shapes reach SQL. Text in a pattern
is escaped, and all values are bound, never written into the statement.
"""

from collections.abc import Awaitable, Callable
from datetime import date, timedelta
from decimal import Decimal
from typing import Any, NamedTuple
from uuid import UUID

from fastapi import HTTPException
from sqlalchemy import (
    ARRAY,
    Boolean,
    Date,
    Integer,
    String,
    Uuid,
    and_,
    cast,
    false,
    func,
    literal,
    not_,
    or_,
    true,
)
from sqlalchemy.dialects.postgresql import ARRAY as PgArray
from sqlalchemy.sql.elements import ColumnElement

from app.inputs import storable
from app.models import TableColumn, TableRow
from app.tables.kinds import KINDS, Scope
from app.tables.reads import Context, family, read

MAX_CONDITIONS = 50
MAX_IDS = 200
MAX_DEPTH = 5
TEXT_LIMIT = 1000
NOT_A_FILTER = "A filter is a group or a condition."
UNKNOWN_COLUMN = "Pick a column of this table."
PERIODS = (
    "today",
    "yesterday",
    "tomorrow",
    "last_7_days",
    "next_7_days",
    "last_30_days",
    "next_30_days",
    "this_week",
    "this_month",
    "this_year",
)
UNSORTED = frozenset({"choices", "link", "file", "lookup"})

EMPTY = frozenset({"empty", "not_empty"})
TEXT_SHAPES = {
    "is": "{}",
    "is_not": "{}",
    "contains": "%{}%",
    "not_contains": "%{}%",
    "starts": "{}%",
    "ends": "%{}",
}
NEGATED = frozenset({"is_not", "not_contains"})
NUMBER_TESTS: dict[str, Callable[[ColumnElement[Any], Decimal], ColumnElement[bool]]] = {
    "=": lambda read, value: read == value,
    "!=": lambda read, value: or_(read.is_(None), read != value),
    "<": lambda read, value: read < value,
    "<=": lambda read, value: read <= value,
    ">": lambda read, value: read > value,
    ">=": lambda read, value: read >= value,
}
DATE_TESTS: dict[str, Callable[[ColumnElement[Any], date], ColumnElement[bool]]] = {
    "is": lambda day, value: day == value,
    "before": lambda day, value: day < value,
    "after": lambda day, value: day > value,
    "on_or_before": lambda day, value: day <= value,
    "on_or_after": lambda day, value: day >= value,
}
OPS: dict[str, frozenset[str]] = {
    "text": frozenset(TEXT_SHAPES) | EMPTY,
    "lookup": frozenset(TEXT_SHAPES) | EMPTY,
    "number": frozenset(NUMBER_TESTS) | EMPTY,
    "date": frozenset(DATE_TESTS) | {"within"} | EMPTY,
    "moment": frozenset(DATE_TESTS) | {"within"} | EMPTY,
    "checkbox": frozenset({"is"}),
    "choice": frozenset({"any_of", "none_of"}) | EMPTY,
    "choices": frozenset({"any_of", "none_of", "all_of"}) | EMPTY,
    "person": frozenset({"any_of", "none_of"}) | EMPTY,
    "link": frozenset({"any_of", "none_of", "all_of"}) | EMPTY,
    "file": EMPTY,
}


class Ctx(NamedTuple):
    """The session and team, the read context of the book, and the columns of the table itself:
    a filter, a search and a sort name only the table's own columns."""

    scope: Scope
    context: Context
    own: dict[str, TableColumn]


Handler = Callable[
    [Ctx, TableColumn, ColumnElement[Any], str, object], Awaitable[ColumnElement[bool]]
]


async def checked(ctx: Ctx, kind: str, options: dict[str, Any], value: object) -> object:
    try:
        return await KINDS[kind].check(ctx.scope, options, value)
    except ValueError as error:
        raise HTTPException(422, str(error)) from None


def needed_text(value: object) -> str:
    """Text to look for: one to 1000 characters, with no NUL and no lone surrogate."""
    if not isinstance(value, str) or value == "":
        raise HTTPException(422, "Give some text to look for.")
    try:
        text = storable(value)
    except ValueError as error:
        raise HTTPException(422, str(error)) from None
    if len(text) > TEXT_LIMIT:
        raise HTTPException(422, f"Use at most {TEXT_LIMIT} characters.")
    return text


def like(text: str) -> str:
    """The text with `%` and `_` (and the escape itself) made to mean themselves."""
    return text.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


async def text_condition(
    ctx: Ctx, column: TableColumn, read: ColumnElement[Any], op: str, value: object
) -> ColumnElement[bool]:
    hit = read.ilike(TEXT_SHAPES[op].format(like(needed_text(value))))
    return or_(read.is_(None), not_(hit)) if op in NEGATED else hit


async def number_condition(
    ctx: Ctx, column: TableColumn, read: ColumnElement[Any], op: str, value: object
) -> ColumnElement[bool]:
    # The value is checked as a number whatever the column is: a formula or lookup is only
    # worked out, so its own kind would refuse every number that is compared with it.
    number = Decimal(str(await checked(ctx, "number", {}, value)))
    return NUMBER_TESTS[op](read, number)


def local_day(column: TableColumn, ctx: Context) -> ColumnElement[Any]:
    """The day a value falls on in the zone of the request. A date without a time is its own day."""
    value = read(column, TableRow, ctx)
    if family(column, ctx) == "moment":
        return cast(func.timezone(ctx.zone, value), Date)
    return value


async def date_condition(
    ctx: Ctx, column: TableColumn, read: ColumnElement[Any], op: str, value: object
) -> ColumnElement[bool]:
    day = local_day(column, ctx.context)
    if op == "within":
        if not isinstance(value, str) or value not in PERIODS:
            raise HTTPException(422, "Pick a period from the list.")
        start, end = window(value, ctx.context.today)
        return and_(day >= start, day < end)
    text = await checked(ctx, "date", {"time": False}, value)
    return DATE_TESTS[op](day, date.fromisoformat(str(text)))


async def checkbox_condition(
    ctx: Ctx, column: TableColumn, read: ColumnElement[Any], op: str, value: object
) -> ColumnElement[bool]:
    if not isinstance(value, bool):
        raise HTTPException(422, "Pick true or false.")
    return read.is_(True) if value else or_(read.is_(None), read.is_(False))


def ids_of(value: object) -> list[str]:
    """Up to 200 ids, each a UUID. They are not looked up, so a choice, row or person that is gone
    matches nothing, and a saved filter still runs."""
    if (
        not isinstance(value, list)
        or len(value) > MAX_IDS
        or not all(isinstance(i, str) for i in value)
    ):
        raise HTTPException(422, f"Give a list of at most {MAX_IDS} ids to match.")
    try:
        return [str(UUID(item)) for item in value]
    except ValueError:
        raise HTTPException(422, f"Give a list of at most {MAX_IDS} ids to match.") from None


async def choice_condition(
    ctx: Ctx, column: TableColumn, read: ColumnElement[Any], op: str, value: object
) -> ColumnElement[bool]:
    ids = ids_of(value)
    if op == "any_of":
        return read.in_(ids)
    return or_(read.is_(None), read.not_in(ids))


async def choices_condition(
    ctx: Ctx, column: TableColumn, read: ColumnElement[Any], op: str, value: object
) -> ColumnElement[bool]:
    ids = text_array(ids_of(value))
    if op == "any_of":
        return func.jsonb_exists_any(read, ids, type_=Boolean)
    if op == "all_of":
        return func.jsonb_exists_all(read, ids, type_=Boolean)
    return or_(read.is_(None), not_(func.jsonb_exists_any(read, ids, type_=Boolean)))


async def person_condition(
    ctx: Ctx, column: TableColumn, read: ColumnElement[Any], op: str, value: object
) -> ColumnElement[bool]:
    people = [UUID(id) for id in ids_of(value)]
    hit = read.in_(people)
    return or_(read.is_(None), not_(hit)) if op == "none_of" else hit


async def link_condition(
    ctx: Ctx, column: TableColumn, read: ColumnElement[Any], op: str, value: object
) -> ColumnElement[bool]:
    rows = [UUID(id) for id in ids_of(value)]
    ids = cast(read, PgArray(Uuid))
    if op == "any_of":
        return ids.overlap(rows)
    if op == "all_of":
        return ids.contains(rows)
    return or_(read.is_(None), not_(ids.overlap(rows)))


HANDLERS: dict[str, Handler] = {
    "text": text_condition,
    "lookup": text_condition,
    "number": number_condition,
    "date": date_condition,
    "moment": date_condition,
    "checkbox": checkbox_condition,
    "choice": choice_condition,
    "choices": choices_condition,
    "person": person_condition,
    "link": link_condition,
}
EMPTINESS: dict[str, Callable[[ColumnElement[Any]], ColumnElement[bool]]] = {
    "empty": lambda read: read.is_(None),
    "not_empty": lambda read: read.is_not(None),
}


async def condition(
    ctx: Ctx, column: TableColumn, op: object, value: object
) -> ColumnElement[bool]:
    kind_family = family(column, ctx.context)
    if not isinstance(op, str) or op not in OPS[kind_family]:
        raise HTTPException(422, f"The {column.title} column does not take {op}.")
    value_read = read(column, TableRow, ctx.context)
    if op in EMPTY:
        return EMPTINESS[op](value_read)
    if value is None:
        raise HTTPException(422, f"Give a value for the filter on {column.title}.")
    return await HANDLERS[kind_family](ctx, column, value_read, op, value)


async def compile_tree(ctx: Ctx, node: object, depth: int, seen: list[int]) -> ColumnElement[bool]:
    """A group of `all` or `any` or one condition. An empty group matches every row."""
    if not isinstance(node, dict):
        raise HTTPException(422, NOT_A_FILTER)
    groups = [key for key in ("all", "any") if key in node]
    if groups:
        children = node[groups[0]]
        if len(node) != 1 or not isinstance(children, list):
            raise HTTPException(422, NOT_A_FILTER)
        if depth > MAX_DEPTH:
            raise HTTPException(422, f"Nest groups at most {MAX_DEPTH} deep.")
        parts = [await compile_tree(ctx, child, depth + 1, seen) for child in children]
        if not parts:
            return true()
        return and_(*parts) if groups[0] == "all" else or_(*parts)
    if not {"column", "op"} <= set(node) or set(node) - {"column", "op", "value"}:
        raise HTTPException(422, NOT_A_FILTER)
    seen[0] += 1
    if seen[0] > MAX_CONDITIONS:
        raise HTTPException(422, f"A filter holds at most {MAX_CONDITIONS} conditions.")
    column = ctx.own.get(str(node["column"]))
    if column is None:
        raise HTTPException(422, UNKNOWN_COLUMN)
    return await condition(ctx, column, node["op"], node.get("value"))


def text_array(ids: list[str]) -> ColumnElement[Any]:
    return cast(literal(ids, ARRAY(String)), ARRAY(String))


def search_condition(ctx: Ctx, text: str) -> ColumnElement[bool]:
    """Rows where a text column holds the text, in any letter case, or a number holds it as written,
    or a choice's name holds it. The choices are read from the columns, so no query is needed."""
    pattern = f"%{like(text)}%"
    needle = text.casefold()
    hits: list[ColumnElement[bool]] = []
    for column in ctx.own.values():
        kind_family = family(column, ctx.context)
        value = read(column, TableRow, ctx.context)
        if kind_family in ("text", "lookup"):
            hits.append(value.ilike(pattern))
        elif kind_family == "number":
            hits.append(cast(func.trim_scale(value), String).ilike(pattern))
        elif kind_family in {"choice", "choices"}:
            named = [c["id"] for c in column.options["choices"] if needle in c["name"].casefold()]
            if kind_family == "choice":
                hits.append(value.in_(named))
            else:
                hits.append(func.jsonb_exists_any(value, text_array(named), type_=Boolean))
    return or_(*hits) if hits else false()


def sort_expression(column: TableColumn, ctx: Context) -> ColumnElement[Any]:
    """One value per row to sort by. A choice sorts by the order of its choices."""
    kind_family = family(column, ctx)
    if kind_family in UNSORTED:
        raise HTTPException(422, f"You cannot sort by {column.title}.")
    value = read(column, TableRow, ctx)
    if kind_family != "choice":
        return value
    order = [choice["id"] for choice in column.options["choices"]]
    return func.array_position(
        cast(literal(order, ARRAY(String)), ARRAY(String)), value, type_=Integer
    )


def window(period: str, today: date) -> tuple[date, date]:
    """The first day of a period and the day after its last, counted from today.

    The last 7 or 30 days are the days before today, and the next ones the days after it.
    A week starts on a Monday.
    """
    day = timedelta(days=1)
    monday = today - timedelta(days=today.weekday())
    next_month = date(today.year + (today.month == 12), today.month % 12 + 1, 1)
    spans = {
        "today": (today, today + day),
        "yesterday": (today - day, today),
        "tomorrow": (today + day, today + 2 * day),
        "last_7_days": (today - 7 * day, today),
        "next_7_days": (today + day, today + 8 * day),
        "last_30_days": (today - 30 * day, today),
        "next_30_days": (today + day, today + 31 * day),
        "this_week": (monday, monday + 7 * day),
        "this_month": (today.replace(day=1), next_month),
        "this_year": (date(today.year, 1, 1), date(today.year + 1, 1, 1)),
    }
    return spans[period]
