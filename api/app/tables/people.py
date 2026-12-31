"""A person who leaves a team is taken out of the person cells of its books, in the same change."""

from uuid import UUID

from sqlalchemy import or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import Book, BookTable, TableColumn, TableRow


async def drop_person(session: AsyncSession, team_id: UUID, user_id: UUID) -> list[UUID]:
    """Empties the person cells that hold this person. Returns the books whose rows changed.

    Call with the team locked. The books are locked here, in id order, before any row is read,
    so a row that another request is changing is read only after that change is stored.
    """
    await session.scalars(
        select(Book.id).where(Book.team_id == team_id).order_by(Book.id).with_for_update()
    )
    columns = await session.execute(
        select(TableColumn.id)
        .join(BookTable, BookTable.id == TableColumn.table_id)
        .join(Book, Book.id == BookTable.book_id)
        .where(Book.team_id == team_id, TableColumn.kind == "person")
    )
    keys = [str(column) for column in columns.scalars()]
    if not keys:
        return []
    held = or_(*[TableRow.cells.contains({key: str(user_id)}) for key in keys])
    found = await session.execute(
        select(TableRow, Book.id)
        .join(BookTable, BookTable.id == TableRow.table_id)
        .join(Book, Book.id == BookTable.book_id)
        .where(Book.team_id == team_id, held)
    )
    books: set[UUID] = set()
    for row, book_id in found.tuples():
        row.cells = {
            key: value
            for key, value in row.cells.items()
            if not (key in keys and value == str(user_id))
        }
        books.add(book_id)
    return list(books)
