"""Querying the rows of a table: a filter, a search and a sort, and pages from the last row.

A page is found by the sort values and the place of its last row, not by an offset, so rows that
come in between two pages neither repeat nor vanish. The place is read again by the row's id when
a page is asked for, so a row that moved is found where it is now. A row that is gone is found by
the place in the page link. Rows with an empty sort value come last in each sort.
"""

from collections.abc import Awaitable, Callable
from datetime import date, datetime
from decimal import Decimal
from typing import Any, Literal
from uuid import UUID
from zoneinfo import ZoneInfo

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy import and_, func, literal, or_, select
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.sql.elements import ColumnElement
from sqlalchemy.types import Boolean, Date, DateTime, Integer, Numeric, String, TypeEngine, Uuid

from app.auth import CurrentUser
from app.boards.access import find
from app.db import Session
from app.inputs import storable
from app.models import BookTable, TableColumn, TableRow
from app.tables.filters import (
    TEXT_LIMIT,
    Ctx,
    compile_tree,
    needed_text,
    search_condition,
    sort_expression,
)
from app.tables.kinds import BAD_ZONE, Scope, number_text, zone_of
from app.tables.shape import RowOut, columns_of, context_for, shape

router = APIRouter(prefix="/api")

PAGE = 200
MAX_SORTS = 3
INT_RANGE = range(-(2**31), 2**31)
STATEMENT_TIMEOUT = "10s"
QUERY_CANCELED = "57014"
INVALID_PARAMETER = "22023"
SLOW = "That query took too long. Narrow the filter or the sort."
BAD_PAGE = "That page link is not valid."
NO_SORT_COLUMN = "Pick a column of this table to sort by."
SORTED_TWICE = "Sort by each column once."


class SortBy(BaseModel):
    column: UUID
    dir: Literal["asc", "desc"] = "asc"


class Cursor(BaseModel):
    """Where a page ends: the sort values of its last row (as text), its place and its id."""

    sort: list[str | None] = Field(default_factory=list, max_length=MAX_SORTS)
    position: int
    id: UUID


class QueryBody(BaseModel):
    filter: object | None = None
    sort: list[SortBy] = Field(default_factory=list, max_length=MAX_SORTS)
    search: str | None = Field(default=None, max_length=TEXT_LIMIT)
    after: Cursor | None = None
    limit: int = Field(default=50, ge=1, le=PAGE)
    zone: str = "UTC"


class QueryOut(BaseModel):
    rows: list[RowOut]
    total: int
    next: Cursor | None


def read_moment(text: str) -> datetime:
    moment = datetime.fromisoformat(text)
    if moment.tzinfo is None:
        raise ValueError("A time needs its zone.")
    return moment


def read_flag(text: str) -> bool:
    return {"True": True, "False": False}[text]


def read_position(text: str) -> int:
    number = int(text)
    if number not in INT_RANGE:
        raise ValueError("Out of range.")
    return number


# How each type of a sort value reads its text back, when a page link carries it.
READ_BACK: dict[type[TypeEngine[Any]], Callable[[str], object]] = {
    Numeric: lambda text: Decimal(number_text(text)),
    Date: date.fromisoformat,
    DateTime: read_moment,
    Integer: read_position,
    Uuid: UUID,
    Boolean: read_flag,
    String: storable,
}


def encode(value: object) -> str | None:
    return None if value is None else str(value)


def key_value(sort: ColumnElement[Any], text: str | None) -> object:
    if text is None:
        return None
    reader = next(read for kind, read in READ_BACK.items() if isinstance(sort.type, kind))
    try:
        return reader(text)
    except (ValueError, KeyError):
        raise HTTPException(422, BAD_PAGE) from None


def cursor_values(sorts: list[ColumnElement[Any]], cursor: Cursor) -> list[object]:
    """The sort values of a page link, read back by the type of each sort. A bad one is refused."""
    if len(cursor.sort) != len(sorts) or cursor.position not in INT_RANGE:
        raise HTTPException(422, BAD_PAGE)
    return [key_value(sort, text) for sort, text in zip(sorts, cursor.sort, strict=True)]


async def place_of(session: AsyncSession, table_id: UUID, cursor: Cursor) -> int:
    """Where a page ends: the row's present place if it is still in the table, else the link's."""
    present = await session.scalar(
        select(TableRow.position).where(TableRow.id == cursor.id, TableRow.table_id == table_id)
    )
    return cursor.position if present is None else present


def after_clause(
    sorts: list[tuple[ColumnElement[Any], bool]],
    values: list[object],
    position: int,
    id: UUID,
) -> ColumnElement[bool]:
    """The rows that come after a page's last row in the order of the query.

    The sort values are compared one after another. An empty value comes after every other one,
    so nothing comes after an empty value in its own sort, and every value comes before it.
    """
    clauses: list[ColumnElement[bool]] = []
    same: list[ColumnElement[bool]] = []
    for (sort, desc), value in zip(sorts, values, strict=True):
        if value is None:
            same.append(sort.is_(None))
            continue
        # Bound with the column's type: SQLAlchemy refuses to order a boolean against True or False.
        bound = literal(value, type_=sort.type)
        beyond = sort < bound if desc else sort > bound
        clauses.append(and_(*same, or_(beyond, sort.is_(None))))
        same.append(sort == bound)
    ahead = or_(TableRow.position > position, and_(TableRow.position == position, TableRow.id > id))
    clauses.append(and_(*same, ahead))
    return or_(*clauses)


async def conditions_of(
    ctx: Ctx,
    table_id: UUID,
    filter: object | None,
    search: str | None,
    searched: dict[str, TableColumn] | None = None,
) -> list[ColumnElement[bool]]:
    """The rows of a table that a filter and a search keep. Shared by the query and the summary.

    The search looks in `searched` when it is given (a public view searches its public columns),
    and in all the table's columns otherwise. A filter always names any column of the table.
    """
    seen = [0]
    conditions: list[ColumnElement[bool]] = [TableRow.table_id == table_id]
    if filter is not None:
        conditions.append(await compile_tree(ctx, filter, 1, seen))
    text = (search or "").strip()
    if text:
        scope = ctx if searched is None else Ctx(ctx.scope, ctx.context, searched)
        conditions.append(search_condition(scope, needed_text(text)))
    return conditions


async def rows_matching(
    session: AsyncSession, team_id: UUID, table_id: UUID, filter: object
) -> ColumnElement[bool]:
    """The rows of a table that a filter in the query's shape keeps. A change removes them."""
    columns = await columns_of(session, table_id)
    context = await context_for(session, table_id)
    ctx = Ctx(Scope(session, team_id), context, {str(c.id): c for c in columns})
    return and_(*await conditions_of(ctx, table_id, filter, None))


async def guarded[T](session: AsyncSession, work: Callable[[], Awaitable[T]]) -> T:
    """Runs a read with the statement timeout. A bad zone or a timeout is answered as a sentence."""
    await session.execute(select(func.set_config("statement_timeout", STATEMENT_TIMEOUT, True)))
    try:
        return await work()
    except DBAPIError as error:
        code = getattr(error.orig, "sqlstate", None)
        if code == INVALID_PARAMETER:
            raise HTTPException(422, BAD_ZONE) from None
        if code != QUERY_CANCELED:
            raise
        raise HTTPException(422, SLOW) from None


async def run(
    session: AsyncSession,
    team_id: UUID,
    table_id: UUID,
    columns: list[TableColumn],
    body: QueryBody,
    zone: ZoneInfo,
    searched: dict[str, TableColumn] | None = None,
) -> QueryOut:
    context = await context_for(session, table_id, zone)
    ctx = Ctx(Scope(session, team_id), context, {str(c.id): c for c in columns})
    conditions = await conditions_of(ctx, table_id, body.filter, body.search, searched)
    if len({item.column for item in body.sort}) != len(body.sort):
        raise HTTPException(422, SORTED_TWICE)
    sorts: list[tuple[ColumnElement[Any], bool]] = []
    for item in body.sort:
        column = ctx.own.get(str(item.column))
        if column is None:
            raise HTTPException(422, NO_SORT_COLUMN)
        sorts.append((sort_expression(column, context), item.dir == "desc"))
    base = and_(*conditions)
    total = await session.scalar(select(func.count()).where(base))
    query = select(TableRow, *(sort for sort, _ in sorts)).where(base)
    if body.after is not None:
        values = cursor_values([sort for sort, _ in sorts], body.after)
        position = await place_of(session, table_id, body.after)
        query = query.where(after_clause(sorts, values, position, body.after.id))
    for sort, desc in sorts:
        query = query.order_by(sort.is_(None), sort.desc() if desc else sort.asc())
    found = (
        await session.execute(query.order_by(TableRow.position, TableRow.id).limit(body.limit + 1))
    ).all()
    page = found[: body.limit]
    shown = await shape(session, context, columns, [row[0] for row in page])
    next_ = None
    if len(found) > body.limit:
        last = page[-1]
        next_ = Cursor(
            sort=[encode(value) for value in last[1:]], position=last[0].position, id=last[0].id
        )
    return QueryOut(rows=shown, total=total or 0, next=next_)


@router.post("/tables/{table_id}/query")
async def query_rows(
    table_id: UUID, body: QueryBody, user: CurrentUser, session: Session
) -> QueryOut:
    _, book, _ = await find(session, BookTable, table_id, user.id, "viewer")
    zone = zone_of(body.zone)
    columns = await columns_of(session, table_id)
    return await guarded(session, lambda: run(session, book.team_id, table_id, columns, body, zone))
