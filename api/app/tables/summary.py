"""Summaries of a table: measures of its rows, grouped by one column and split by another.

The rows are counted in one query, grouped by the keys. The groups are ordered and cut here: at
most 200 groups and 50 split values are listed, and `more` counts the groups that are left out.
The filter and the search are the ones the query route uses.
"""

from collections import defaultdict
from collections.abc import Sequence
from datetime import date, datetime
from typing import Any, Literal
from uuid import UUID
from zoneinfo import ZoneInfo

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy import Numeric, and_, cast, func, select, true
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.sql.elements import ColumnElement

from app.auth import CurrentUser
from app.boards.access import find
from app.db import Session
from app.models import BookTable, TableColumn, TableRow
from app.tables.filters import TEXT_LIMIT, Ctx
from app.tables.kinds import Scope, zone_of
from app.tables.query import conditions_of, guarded
from app.tables.reads import Context, family
from app.tables.shape import columns_of, context_for, present
from app.tables.summary_keys import (
    DATE_FAMILIES,
    Grouping,
    grouping,
    names_of,
    rank,
    shown,
    value_of,
)

router = APIRouter(prefix="/api")

MAX_MEASURES = 20
MAX_GROUPS = 200
MAX_SPLIT = 50
NOT_GROUPED = frozenset({"long_text", "file", "lookup"})
COUNTS = frozenset({"count", "filled", "empty", "checked"})
NUMBER_OR_DATE = frozenset({"number", "date", "moment"})
NO_COLUMN = "Count takes no column."
NEEDS_COLUMN = "needs a column."
UNKNOWN_COLUMN = "Pick a column of this table."
NOT_GROUPABLE = "You cannot group by"
STEP_NEEDED = "Pick a step for a date: day, week, month or year."
STEP_FOR_DATES = "A step is only for a date column."

Measure = Literal["count", "filled", "empty", "sum", "average", "min", "max", "checked"]
Step = Literal["day", "week", "month", "year"]


class MeasureIn(BaseModel):
    measure: Measure
    column: UUID | None = None


class SummaryBody(BaseModel):
    filter: object | None = None
    search: str | None = Field(default=None, max_length=TEXT_LIMIT)
    zone: str = "UTC"
    by: UUID | None = None
    step: Step | None = None
    split: UUID | None = None
    measures: list[MeasureIn] = Field(min_length=1, max_length=MAX_MEASURES)


class GroupOut(BaseModel):
    key: Any
    split: Any
    values: list[Any]
    count: int


class SummaryOut(BaseModel):
    groups: list[GroupOut]
    more: int
    total: int


def grouped(ctx: Ctx, column_id: UUID | None) -> TableColumn | None:
    if column_id is None:
        return None
    column = ctx.own.get(str(column_id))
    if column is None:
        raise HTTPException(422, UNKNOWN_COLUMN)
    if column.kind in NOT_GROUPED:
        raise HTTPException(422, f"{NOT_GROUPABLE} {column.title}.")
    return column


def check_step(step: str | None, dates: list[TableColumn]) -> str | None:
    """A date needs a step, and only a date takes one."""
    if dates and step is None:
        raise HTTPException(422, STEP_NEEDED)
    if step is not None and not dates:
        raise HTTPException(422, STEP_FOR_DATES)
    return step


def measure_of(ctx: Ctx, item: MeasureIn) -> tuple[str, TableColumn | None]:
    """A measure and its column, checked: a count takes none, the others need a fitting kind."""
    if item.measure == "count":
        if item.column is not None:
            raise HTTPException(422, NO_COLUMN)
        return "count", None
    if item.column is None:
        raise HTTPException(422, f"{item.measure} {NEEDS_COLUMN}")
    column = ctx.own.get(str(item.column))
    if column is None:
        raise HTTPException(422, UNKNOWN_COLUMN)
    fitting = family(column, ctx.context)
    if item.measure in ("sum", "average") and fitting != "number":
        raise HTTPException(422, f"{item.measure} needs numbers, and {column.title} has none.")
    if item.measure in ("min", "max") and fitting not in NUMBER_OR_DATE:
        raise HTTPException(422, f"{item.measure} needs numbers or dates, not {column.title}.")
    if item.measure == "checked" and fitting != "checkbox":
        raise HTTPException(422, f"checked needs a checkbox, and {column.title} is not one.")
    return item.measure, column


def aggregate(name: str, column: TableColumn | None, ctx: Context) -> ColumnElement[Any]:
    """The aggregate of one measure over the rows of a group."""
    if column is None:
        return func.count()
    value = value_of(column, ctx)
    if name == "filled":
        return func.count(value)
    if name == "empty":
        return func.count().filter(value.is_(None))
    if name == "checked":
        return func.count().filter(value.is_(True))
    if name == "sum":
        return func.sum(value)
    if name == "average":
        return func.round(cast(func.avg(value), Numeric), 6)
    return func.min(value) if name == "min" else func.max(value)


def measure_shown(
    name: str, column: TableColumn | None, ctx: Context, zone: ZoneInfo, value: object
) -> object:
    """A measure's value as the answer gives it: counts as numbers, sums as text."""
    if name in COUNTS:
        return value
    if name == "sum":
        return present("number", 0 if value is None else value)
    if value is None or (column is not None and family(column, ctx) == "number"):
        return present("number", value)
    if isinstance(value, datetime):
        return value.astimezone(zone).isoformat()
    return value.isoformat() if isinstance(value, date) else value


async def run_summary(
    session: AsyncSession,
    team_id: UUID,
    table_id: UUID,
    columns: list[TableColumn],
    body: SummaryBody,
    zone: ZoneInfo,
) -> SummaryOut:
    context = await context_for(session, table_id, zone)
    ctx = Ctx(Scope(session, team_id), context, {str(c.id): c for c in columns})
    by_column = grouped(ctx, body.by)
    split_column = grouped(ctx, body.split)
    dates = [c for c in (by_column, split_column) if c and family(c, context) in DATE_FAMILIES]
    step = check_step(body.step, dates)
    measures = [measure_of(ctx, item) for item in body.measures]
    keys = [grouping(c, context, step) for c in (by_column, split_column) if c is not None]
    conditions = await conditions_of(ctx, table_id, body.filter, body.search)
    base = and_(*conditions)
    query = select(
        *(g.expr for g in keys), func.count(), *(aggregate(n, c, context) for n, c in measures)
    )
    query = query.select_from(TableRow)
    for group in keys:
        if group.lateral is not None:
            query = query.outerjoin(group.lateral, true())
    query = query.where(base)
    if keys:
        query = query.group_by(*(g.expr for g in keys))
    found = (await session.execute(query)).all()
    total = await session.scalar(select(func.count()).where(base))
    return await shape_groups(
        session, context, by_column, split_column, keys, measures, found, zone, total or 0
    )


async def shape_groups(
    session: AsyncSession,
    context: Context,
    by_column: TableColumn | None,
    split_column: TableColumn | None,
    keys: list[Grouping],
    measures: list[tuple[str, TableColumn | None]],
    found: Sequence[Any],
    zone: ZoneInfo,
    total: int,
) -> SummaryOut:
    """Orders the groups, cuts them to the limits, and names the cut ones in `more`."""
    width = len(keys)
    by_at = 0 if by_column is not None else None
    split_at = (1 if by_column is not None else 0) if split_column is not None else None
    pairs: list[tuple[Any, Any, int, list[Any]]] = []
    for row in found:
        values = list(row)
        key = values[by_at] if by_at is not None else None
        split = values[split_at] if split_at is not None else None
        n = values[width]
        pairs.append((key, split, n, values[width + 1 :]))
    totals_key: defaultdict[Any, int] = defaultdict(int)
    totals_split: defaultdict[Any, int] = defaultdict(int)
    for key, split, n, _ in pairs:
        totals_key[key] += n
        totals_split[split] += n
    names_key = await names_of(
        session, context, by_column, [k for k in totals_key if k is not None]
    )
    names_split = await names_of(
        session, context, split_column, [s for s in totals_split if s is not None]
    )
    ranked_splits = sorted(
        totals_split,
        key=lambda s: rank(split_column, context, s, totals_split[s], names_split),
    )
    kept_splits = set(ranked_splits[:MAX_SPLIT])
    kept = [pair for pair in pairs if pair[1] in kept_splits]
    kept.sort(
        key=lambda pair: (
            rank(by_column, context, pair[0], totals_key[pair[0]], names_key),
            rank(split_column, context, pair[1], totals_split[pair[1]], names_split),
        )
    )
    listed = kept[:MAX_GROUPS]
    groups = [
        GroupOut(
            key=shown(by_column, context, key, names_key),
            split=shown(split_column, context, split, names_split),
            values=[
                measure_shown(name, column, context, zone, value)
                for (name, column), value in zip(measures, shown_values, strict=True)
            ],
            count=n,
        )
        for key, split, n, shown_values in listed
    ]
    return SummaryOut(groups=groups, more=len(pairs) - len(groups), total=total)


@router.post("/tables/{table_id}/summary")
async def summarise(
    table_id: UUID, body: SummaryBody, user: CurrentUser, session: Session
) -> SummaryOut:
    _, book, _ = await find(session, BookTable, table_id, user.id, "viewer")
    zone = zone_of(body.zone)
    columns = await columns_of(session, table_id)
    return await guarded(
        session, lambda: run_summary(session, book.team_id, table_id, columns, body, zone)
    )
