"""Search in a book: the rows that hold the text, table by table, with the piece of the cell that
holds it. It finds rows with the same condition as the query route, and checks each row's cells
here so that a hit can be shown."""

from time import monotonic
from uuid import UUID

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy import func, select
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth import CurrentUser
from app.boards.access import find
from app.db import Session
from app.models import Book, BookTable, TableColumn, TableRow
from app.tables.filters import SEARCHED, TEXT_LIMIT, needed_text, search_condition
from app.tables.kinds import CHOICE_KINDS
from app.tables.query import QUERY_CANCELED, SLOW
from app.tables.views_use import table_columns

router = APIRouter(prefix="/api")

PER_TABLE = 20
IN_ALL = 100
PIECE = 200
TOTAL_MS = 10_000  # the statement timeout of the query route, for the whole search
CONTEXT = 60


class SearchBody(BaseModel):
    search: str = Field(max_length=TEXT_LIMIT)


class Hit(BaseModel):
    table_id: UUID
    row_id: UUID
    name: str
    column_id: UUID
    text: str


def texts_of(column: TableColumn, value: object) -> list[str]:
    """The text a cell holds that a search looks at: its text, its number as written, or the
    names of its choices. Other kinds are not searched."""
    if value is None:
        return []
    if column.kind in SEARCHED or column.kind == "number":
        return [str(value)]
    if column.kind in CHOICE_KINDS:
        names = {choice["id"]: choice["name"] for choice in column.options.get("choices", [])}
        ids = value if isinstance(value, list) else [value]
        return [names[str(item)] for item in ids if str(item) in names]
    return []


def piece_at(text: str, needle: str) -> str | None:
    """The piece of `text` around the first place `needle` is found in it, in any letter case."""
    found = text.casefold().find(needle)
    if found < 0:
        return None
    start = max(0, found - CONTEXT)
    return text[start : start + PIECE]


def hit_of(
    columns: list[TableColumn], row: TableRow, needle: str
) -> tuple[TableColumn, str] | None:
    """The first column of the row that holds the text, and the piece of it that does."""
    for column in columns:
        for text in texts_of(column, row.cells.get(str(column.id))):
            piece = piece_at(text, needle)
            if piece is not None:
                return column, piece
    return None


async def search_tables(session: AsyncSession, book_id: UUID, text: str) -> list[Hit]:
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
        columns = await table_columns(session, table.id)
        found = await session.scalars(
            select(TableRow)
            .where(
                TableRow.table_id == table.id,
                search_condition(columns, needed_text(text)),
            )
            .order_by(TableRow.position, TableRow.id)
            .limit(PER_TABLE)
        )
        head = str(columns[0].id)
        for row in found:
            hit = hit_of(columns, row, needle)
            if hit is None:
                continue
            column, piece = hit
            shown = row.cells.get(head)
            hits.append(
                Hit(
                    table_id=table.id,
                    row_id=row.id,
                    name="" if shown is None else str(shown),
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
    await find(session, Book, book_id, user.id, "viewer")
    text = body.search.strip()
    if not text:
        return []
    try:
        return await search_tables(session, book_id, text)
    except DBAPIError as error:
        if getattr(error.orig, "sqlstate", None) != QUERY_CANCELED:
            raise
        raise HTTPException(422, SLOW) from None
