"""Tables of a book: titles, order, and removal with the links that lead to them."""

from uuid import UUID

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel
from sqlalchemy import delete, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth import CurrentUser
from app.boards.access import find
from app.crm.guard import refuse_table_in_crm
from app.db import Session
from app.inputs import Title
from app.live_changes import BookTeller
from app.models import Book, BookTable, TableColumn
from app.order import end_of, place
from app.tables.computed import check_after
from app.tables.formula_parse import FormulaError
from app.tables.kinds import settle
from app.tables.shape import context_for
from app.tables.views_use import after_removal, grid_view

router = APIRouter(prefix="/api")

TABLES_PER_BOOK = 50


class NewTable(BaseModel):
    title: Title


class TableChange(BaseModel):
    title: Title | None = None


class Before(BaseModel):
    before: UUID | None


class Made(BaseModel):
    id: UUID
    title: str


async def link_ends(session: AsyncSession, table_id: UUID) -> list[UUID]:
    """The link columns that lead to this table, and the link columns in it, with their partners.

    Every link that leads to a table has its partner in that table, so the columns of this table
    are enough.
    """
    links = await session.scalars(
        select(TableColumn).where(TableColumn.table_id == table_id, TableColumn.kind == "link")
    )
    ids: set[UUID] = set()
    for link in links:
        ids.update((link.id, UUID(link.options["partner"])))
    return list(ids)


@router.post("/books/{book_id}/tables", status_code=201)
async def make_table(
    book_id: UUID, body: NewTable, user: CurrentUser, session: Session, tell: BookTeller
) -> Made:
    book, _, _ = await find(session, Book, book_id, user.id, "member", lock=True)
    held = await session.scalar(select(func.count()).where(BookTable.book_id == book_id))
    if (held or 0) >= TABLES_PER_BOOK:
        raise HTTPException(409, f"A book holds {TABLES_PER_BOOK} tables.")
    table = BookTable(
        book_id=book_id,
        title=body.title,
        position=await end_of(session, BookTable, BookTable.book_id == book_id),
    )
    session.add(table)
    await session.flush()
    session.add(
        TableColumn(
            table_id=table.id,
            title="Name",
            kind="text",
            options=settle("text", {}),
            position=1,
        )
    )
    session.add(grid_view(table.id, 1))
    made = Made(id=table.id, title=table.title)
    await session.commit()
    tell(book.team_id, book.id)
    return made


@router.post("/tables/{table_id}", status_code=204)
async def change_table(
    table_id: UUID, body: TableChange, user: CurrentUser, session: Session, tell: BookTeller
) -> None:
    table, book, _ = await find(session, BookTable, table_id, user.id, "member", lock=True)
    if body.title is not None:
        table.title = body.title
    await session.commit()
    tell(book.team_id, book.id)


@router.post("/tables/{table_id}/move", status_code=204)
async def move_table(
    table_id: UUID, body: Before, user: CurrentUser, session: Session, tell: BookTeller
) -> None:
    table, book, _ = await find(session, BookTable, table_id, user.id, "member", lock=True)
    await place(session, BookTable, BookTable.book_id == book.id, table.id, body.before)
    await session.commit()
    tell(book.team_id, book.id)


async def drop_table(session: AsyncSession, team_id: UUID, table: BookTable) -> None:
    """Removes a table with its columns, and the partners of its links, after every check. Does
    not commit."""
    await refuse_table_in_crm(session, table.id)
    ends = await link_ends(session, table.id)
    ctx = await context_for(session, table.id)
    own = [column.id for column in ctx.columns.values() if column.table_id == table.id]
    try:
        check_after(ctx, {gone: None for gone in [*ends, *own]})
    except FormulaError as error:
        raise HTTPException(409, str(error)) from None
    await after_removal(session, team_id, ctx, [*ends, *own], skip_table=table.id)
    await session.execute(delete(TableColumn).where(TableColumn.id.in_(ends)))
    await session.execute(delete(BookTable).where(BookTable.id == table.id))


@router.delete("/tables/{table_id}", status_code=204)
async def remove_table(
    table_id: UUID, user: CurrentUser, session: Session, tell: BookTeller
) -> None:
    table, book, _ = await find(session, BookTable, table_id, user.id, "member", lock=True)
    await drop_table(session, book.team_id, table)
    await session.commit()
    tell(book.team_id, book.id)
