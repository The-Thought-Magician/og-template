"""Search in a book: the rows that hold the text, table by table, with the piece of the value that
holds it. The rows come from the query route's own search condition, and each value is read the way
the query route reads it, so a formula or a lookup finds and shows its text too. A row the SQL finds
is always shown with a piece.
"""

from time import monotonic
from uuid import UUID

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy import and_, func, select
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth import CurrentUser
from app.boards.access import find
from app.db import Session
from app.models import Book, BookTable, TableColumn, TableRow
from app.tables.computed_kinds import COMPUTED
from app.tables.filters import TEXT_LIMIT, Ctx
from app.tables.kinds import Scope
from app.tables.query import QUERY_CANCELED, SLOW, conditions_of
from app.tables.reads import Context, family, read
from app.tables.shape import context_for, present

router = APIRouter(prefix="/api")

PER_TABLE = 20
IN_ALL = 100
PIECE = 200
TOTAL_MS = 10_000  # the statement timeout of the query route, for the whole search
CONTEXT = 60
# The families the search condition looks into: text, lookups, numbers and choices.
SEARCHED_FAMILIES = frozenset({"text", "lookup", "number", "choice", "choices"})


class SearchBody(BaseModel):
    search: str = Field(max_length=TEXT_LIMIT)


class Hit(BaseModel):
    table_id: UUID
    row_id: UUID
    name: str
    column_id: UUID
    text: str


def texts_of(column: TableColumn, ctx: Context, value: object) -> list[str]:
    """The text a value holds that a search looks at: its text, its number as written, or the
    names of its choices."""
    if value is None:
        return []
    kind_family = family(column, ctx)
    if kind_family in ("text", "lookup"):
        return [str(value)]
    if kind_family == "number":
        shown = present("number", value)
        return [] if shown is None else [str(shown)]
    # Only the choice families reach here: search_tables keeps only SEARCHED_FAMILIES.
    names = {choice["id"]: choice["name"] for choice in column.options.get("choices", [])}
    ids = value if isinstance(value, list) else [value]
    return [names[str(item)] for item in ids if str(item) in names]


def piece_at(text: str, needle: str) -> str | None:
    """The piece of `text` around the first place `needle` is found in it, in any letter case."""
    found = text.casefold().find(needle)
    if found < 0:
        return None
    start = max(0, found - CONTEXT)
    return text[start : start + PIECE]


def hit_of(
    columns: list[TableColumn], ctx: Context, values: list[object], needle: str
) -> tuple[TableColumn, str]:
    """The first column that holds the text, and the piece of it that does. The SQL found the row,
    so some value holds the text: when no piece matches here (a letter case that differs in
    Python), the first value that holds text is shown from its start."""
    fallback: tuple[TableColumn, str] | None = None
    for column, value in zip(columns, values, strict=True):
        for text in texts_of(column, ctx, value):
            piece = piece_at(text, needle)
            if piece is not None:
                return column, piece
            if fallback is None:
                fallback = (column, text[:PIECE])
    return fallback or (columns[0], "")


def name_text(head: TableColumn, ctx: Context, shown: object) -> str:
    """The name of a row as the query route shows it: a worked-out name as it is presented."""
    if shown is None:
        return ""
    if head.kind in COMPUTED:
        return str(present(family(head, ctx), shown))
    return str(shown)


async def search_tables(
    session: AsyncSession, team_id: UUID, book_id: UUID, text: str
) -> list[Hit]:
    needle = text.casefold()
    hits: list[Hit] = []
    started = monotonic()
    tables = await session.scalars(
        select(BookTable)
        .where(BookTable.book_id == book_id)
        .order_by(BookTable.position, BookTable.id)
    )
    for table in tables:
        # Each table gets what is left of the ten seconds, so a book of many tables cannot take
        # ten seconds per table.
        left = TOTAL_MS - round((monotonic() - started) * 1000)
        if left <= 0:
            raise HTTPException(422, SLOW)
        await session.execute(select(func.set_config("statement_timeout", f"{left}ms", True)))
        context = await context_for(session, table.id)
        ordered = sorted(
            (c for c in context.columns.values() if c.table_id == table.id),
            key=lambda c: (c.position, c.id),
        )
        ctx = Ctx(Scope(session, team_id), context, {str(c.id): c for c in ordered})
        head = ordered[0]
        searched = [c for c in ordered if family(c, context) in SEARCHED_FAMILIES]
        name = (
            read(head, TableRow, context) if head.kind in COMPUTED else TableRow.cells[str(head.id)]
        )
        conditions = await conditions_of(ctx, table.id, None, text)
        found = await session.execute(
            select(TableRow.id, name, *(read(c, TableRow, context) for c in searched))
            .where(and_(*conditions))
            .order_by(TableRow.position, TableRow.id)
            .limit(PER_TABLE)
        )
        for row in found.all():
            row_id, shown, *values = tuple(row)
            column, piece = hit_of(searched, context, values, needle)
            hits.append(
                Hit(
                    table_id=table.id,
                    row_id=row_id,
                    name=name_text(head, context, shown),
                    column_id=column.id,
                    text=piece,
                )
            )
            if len(hits) == IN_ALL:
                return hits
    return hits


@router.post("/books/{book_id}/search")
async def search_book(
    book_id: UUID, body: SearchBody, user: CurrentUser, session: Session
) -> list[Hit]:
    book, _, _ = await find(session, Book, book_id, user.id, "viewer")
    text = body.search.strip()
    if not text:
        return []
    try:
        return await search_tables(session, book.team_id, book_id, text)
    except DBAPIError as error:
        if getattr(error.orig, "sqlstate", None) != QUERY_CANCELED:
            raise
        raise HTTPException(422, SLOW) from None
