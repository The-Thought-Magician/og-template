"""Querying the rows of a table: a filter, a search and a sort, and pages from the last row.

A page is found by the sort value of its last row, not by an offset, so rows that come in between
two pages neither repeat nor vanish. Rows with an empty sort value come last in both directions.
"""

from datetime import date, datetime
from decimal import Decimal, InvalidOperation
from typing import Any, Literal
from uuid import UUID
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy import (
    Boolean,
    Date,
    DateTime,
    Integer,
    Numeric,
    String,
    Uuid,
    and_,
    func,
    null,
    or_,
    select,
)
from sqlalchemy.exc import OperationalError
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.sql.elements import ColumnElement
from sqlalchemy.types import TypeEngine

from app.auth import CurrentUser
from app.boards.access import find
from app.db import Session
from app.models import BookTable, TableColumn, TableRow
from app.tables.filters import (
    TEXT_LIMIT,
    Ctx,
    compile_tree,
    needed_text,
    search_condition,
    sort_expression,
)
from app.tables.kinds import Scope
from app.tables.shape import RowOut, columns_of, shape

router = APIRouter(prefix="/api")

PAGE = 200
STATEMENT_TIMEOUT = "10s"
SLOW = "That query took too long. Narrow the filter or the sort."
BAD_PAGE = "That page link is not valid."
BAD_ZONE = "Use a time zone name like Europe/London."
NO_SORT_COLUMN = "Pick a column of this table to sort by."


class SortBy(BaseModel):
    column: UUID
    dir: Literal["asc", "desc"] = "asc"


class Cursor(BaseModel):
    """Where a page ends: the sort value of its last row (as text), its place and its id."""

    sort: str | None = None
    position: int
    id: UUID


class QueryBody(BaseModel):
    filter: object | None = None
    sort: SortBy | None = None
    search: str | None = Field(default=None, max_length=TEXT_LIMIT)
    after: Cursor | None = None
    limit: int = Field(default=50, ge=1, le=PAGE)
    zone: str = "UTC"


class QueryOut(BaseModel):
    rows: list[RowOut]
    total: int
    next: Cursor | None


# How each type of the sort expression reads its text back, when a page link carries it.
READ_BACK: dict[type[TypeEngine[Any]], Any] = {
    Numeric: Decimal,
    Date: date.fromisoformat,
    DateTime: datetime.fromisoformat,
    Integer: int,
    Uuid: UUID,
    Boolean: lambda text: {"True": True, "False": False}[text],
    String: str,
}


def encode(value: object) -> str | None:
    return None if value is None else str(value)


def zone_of(name: str) -> ZoneInfo:
    try:
        return ZoneInfo(name)
    except (ZoneInfoNotFoundError, ValueError):
        raise HTTPException(422, BAD_ZONE) from None


def cursor_value(sort: ColumnElement[Any] | None, cursor: Cursor) -> object:
    if sort is None or cursor.sort is None:
        return None
    try:
        return READ_BACK[type(sort.type)](cursor.sort)
    except (ValueError, KeyError, TypeError, InvalidOperation):
        raise HTTPException(422, BAD_PAGE) from None


def after_clause(
    sort: ColumnElement[Any] | None, desc: bool, cursor: Cursor, value: object
) -> ColumnElement[bool]:
    """The rows that come after the page's last row, in the order of the query."""
    ahead = or_(
        TableRow.position > cursor.position,
        and_(TableRow.position == cursor.position, TableRow.id > cursor.id),
    )
    if sort is None:
        return ahead
    if value is None:
        return and_(sort.is_(None), ahead)
    beyond = sort < value if desc else sort > value
    return or_(beyond, and_(sort == value, ahead), sort.is_(None))


async def run(
    session: AsyncSession,
    team_id: UUID,
    table_id: UUID,
    columns: list[TableColumn],
    body: QueryBody,
    zone: ZoneInfo,
) -> QueryOut:
    ctx = Ctx(
        Scope(session, team_id),
        zone.key,
        datetime.now(zone).date(),
        {str(c.id): c for c in columns},
    )
    seen = [0]
    conditions: list[ColumnElement[bool]] = [TableRow.table_id == table_id]
    if body.filter is not None:
        conditions.append(await compile_tree(ctx, body.filter, 1, seen))
    text = (body.search or "").strip()
    if text:
        conditions.append(search_condition(columns, needed_text(text)))
    sort: ColumnElement[Any] | None = None
    desc = False
    if body.sort is not None:
        column = ctx.columns.get(str(body.sort.column))
        if column is None:
            raise HTTPException(422, NO_SORT_COLUMN)
        sort, desc = sort_expression(column), body.sort.dir == "desc"
    base = and_(*conditions)
    total = await session.scalar(select(func.count()).where(base))
    query = select(TableRow, (sort if sort is not None else null()).label("key")).where(base)
    if body.after is not None:
        value = cursor_value(sort, body.after)
        query = query.where(after_clause(sort, desc, body.after, value))
    if sort is not None:
        query = query.order_by(sort.is_(None), sort.desc() if desc else sort.asc())
    found = (
        await session.execute(query.order_by(TableRow.position, TableRow.id).limit(body.limit + 1))
    ).all()
    page = found[: body.limit]
    shown = await shape(session, columns, [row for row, _ in page])
    next_ = None
    if len(found) > body.limit:
        last, key = page[-1]
        next_ = Cursor(sort=encode(key), position=last.position, id=last.id)
    return QueryOut(rows=shown, total=total or 0, next=next_)


@router.post("/tables/{table_id}/query")
async def query_rows(
    table_id: UUID, body: QueryBody, user: CurrentUser, session: Session
) -> QueryOut:
    _, book, _ = await find(session, BookTable, table_id, user.id, "viewer")
    zone = zone_of(body.zone)
    columns = await columns_of(session, table_id)
    await session.execute(select(func.set_config("statement_timeout", STATEMENT_TIMEOUT, True)))
    try:
        return await run(session, book.team_id, table_id, columns, body, zone)
    except OperationalError:
        raise HTTPException(422, SLOW) from None
