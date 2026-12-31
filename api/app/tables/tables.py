"""Tables of a book: titles, order, and removal with the links that lead to them."""

from uuid import UUID

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel
from sqlalchemy import delete, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth import CurrentUser
from app.boards.access import find
from app.db import Session
from app.inputs import Title
from app.live_changes import BookTeller
from app.models import Book, BookTable, TableColumn
from app.order import end_of, place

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
    """The link columns in this table or leading to it, and the partner of each."""
    links = await session.scalars(
        select(TableColumn).where(
            TableColumn.kind == "link",
            or_(
                TableColumn.table_id == table_id,
                TableColumn.options["table"].astext == str(table_id),
            ),
        )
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


@router.delete("/tables/{table_id}", status_code=204)
async def remove_table(
    table_id: UUID, user: CurrentUser, session: Session, tell: BookTeller
) -> None:
    table, book, _ = await find(session, BookTable, table_id, user.id, "member", lock=True)
    await session.execute(
        delete(TableColumn).where(TableColumn.id.in_(await link_ends(session, table.id)))
    )
    await session.execute(delete(BookTable).where(BookTable.id == table.id))
    await session.commit()
    tell(book.team_id, book.id)
