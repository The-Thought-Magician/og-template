"""The grouping keys of a summary: the SQL value of each key, the names that people and links
show, the order of the groups, and how a key and a measure show in the answer.

A choices or link column gives one key for each of its values: the row is joined to each of them
with a lateral unnest, so a row counts once in each. A date is grouped by its day, week (Monday),
month or year in the zone of the request. Ordering is by the choices' own order, by value for
numbers, dates and checkboxes, and by count (most first) then name for the others.
"""

from dataclasses import dataclass
from datetime import date
from typing import Any
from uuid import UUID

from sqlalchemy import Date, DateTime, Text, Uuid, cast, func, select
from sqlalchemy import column as sa_column
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.sql.elements import ColumnElement
from sqlalchemy.sql.selectable import FromClause

from app.models import TableColumn, TableRow, User
from app.tables.chart_rules import DATE_FAMILIES
from app.tables.filters import local_day
from app.tables.formula_sql import as_text, reference, text_kind
from app.tables.reads import Context, family, read
from app.tables.shape import present

NO_NAME = "Team member"
ORDERED_FAMILIES = frozenset({"number", "date", "moment", "checkbox"})
CHOICE_KINDS = frozenset({"choice", "choices"})


@dataclass(frozen=True)
class Grouping:
    """A grouping column: its key's SQL value, and the lateral join a multi-valued key needs."""

    column: TableColumn
    expr: ColumnElement[Any]
    lateral: FromClause | None


def value_of(column: TableColumn, ctx: Context) -> ColumnElement[Any]:
    """A column's value for a row. A checkbox is never empty: a cell that is not set is false."""
    value = read(column, TableRow, ctx)
    if family(column, ctx) == "checkbox":
        return func.coalesce(value, False)
    return value


def grouping(column: TableColumn, ctx: Context, step: str | None) -> Grouping:
    """The SQL value of a column's key, for a step (day, week, month or year) when it is a date."""
    value = value_of(column, ctx)
    if column.kind == "choices":
        many = func.jsonb_array_elements_text(value).table_valued(sa_column("value", Text))
        lateral = many.render_derived().lateral()
        return Grouping(column, lateral.c.value, lateral)
    if column.kind == "link":
        many = func.unnest(value).table_valued(sa_column("value", Uuid))
        lateral = many.render_derived().lateral()
        return Grouping(column, lateral.c.value, lateral)
    if family(column, ctx) in DATE_FAMILIES:
        assert step is not None, "a date key always has a step"
        day = local_day(column, ctx)
        if step == "day":
            return Grouping(column, cast(day, Date), None)
        start = func.date_trunc(step, cast(day, DateTime))
        return Grouping(column, cast(start, Date), None)
    return Grouping(column, value, None)


async def names_of(
    session: AsyncSession, ctx: Context, column: TableColumn | None, ids: list[UUID]
) -> dict[UUID, str]:
    """The names that a key of a column shows and orders by: a linked row's first column, or a
    member's name. Other keys have no name of their own."""
    if column is None or not ids:
        return {}
    if column.kind == "link":
        target = UUID(column.options["table"])
        head = min(
            (c for c in ctx.columns.values() if c.table_id == target),
            key=lambda c: (c.position, c.id),
        )
        name = as_text(reference(head, TableRow, ctx), text_kind(head, ctx), ctx)
        found = await session.execute(select(TableRow.id, name).where(TableRow.id.in_(ids)))
        return {row: text or "" for row, text in found}
    if family(column, ctx) == "person":
        found = await session.execute(select(User.id, User.name).where(User.id.in_(ids)))
        return {user: name or NO_NAME for user, name in found}
    return {}


def rank(
    column: TableColumn | None, ctx: Context, value: object, total: int, names: dict[UUID, str]
) -> tuple[int, object, object, str]:
    """A sortable place for a key: empty last, then the column's own order."""
    if column is None:
        return (0, 0, "", "")
    if value is None:
        return (1, 0, "", "")
    if column.kind in CHOICE_KINDS:
        order = [choice["id"] for choice in column.options["choices"]]
        index = order.index(value) if value in order else len(order)
        return (0, index, "", "")
    if family(column, ctx) in ORDERED_FAMILIES:
        return (0, 0, value, "")
    label = names.get(value, value) if isinstance(value, UUID) else value
    return (0, -total, str(label), str(value))


def shown(
    column: TableColumn | None, ctx: Context, value: object, names: dict[UUID, str]
) -> object:
    """A key as the answer gives it: a choice or person as its id, a link as its id and name,
    a number as plain text, a day as ISO, a checkbox as true or false."""
    if value is None:
        return None
    if column is not None and column.kind == "link":
        assert isinstance(value, UUID), "a link key is a row's id"
        return {"id": str(value), "name": names.get(value, "")}
    if isinstance(value, bool):
        return value
    if isinstance(value, date):
        return value.isoformat()
    if column is not None and family(column, ctx) == "number":
        return present("number", value)
    return str(value)
