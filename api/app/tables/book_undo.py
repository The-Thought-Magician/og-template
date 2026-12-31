"""Undo for the last AI change to a book. It takes back what that change made, and only when the
book is still as the change left it: nothing made was edited, and nothing was added or removed
since, and nothing it made was renamed. A removal or a changed kind cannot be put back, so such a
change is refused."""

from uuid import UUID

from fastapi import APIRouter, HTTPException
from sqlalchemy import delete, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth import CurrentUser
from app.boards.access import find
from app.db import Session
from app.live_changes import BookTeller
from app.models import Book, BookAction, BookTable, TableColumn, TableForm, TableRow, TableView
from app.tables.book_build import counts_of

router = APIRouter(prefix="/api")

NOTHING = "There is no AI change to undo here."
REMOVED = "That change removed or changed things. Those cannot be put back."
CHANGED = "Someone changed these since, so Undo cannot take them back."


async def last_change(session: AsyncSession, book_id: UUID) -> BookAction | None:
    """The newest change that is not waiting for a confirmation, whether or not it is undone."""
    return await session.scalar(
        select(BookAction)
        .where(BookAction.book_id == book_id, BookAction.state != "waiting")
        .order_by(BookAction.created_at.desc(), BookAction.id.desc())
        .limit(1)
    )


async def changed_since(session: AsyncSession, book_id: UUID, action: BookAction) -> bool:
    """True when the things the change made are not as it left them."""
    made = action.made
    rows: list[str] = made.get("rows", [])
    if rows:
        edited = await session.scalar(
            select(func.count())
            .select_from(TableRow)
            .where(TableRow.id.in_(rows), TableRow.updated_at != TableRow.created_at)
        )
        if edited:
            return True
    names: dict[str, str] = made.get("names", {})
    for model in (BookTable, TableColumn, TableView, TableForm):
        named = await session.execute(
            select(model.id, model.title).where(model.id.in_(list(names)))
        )
        if any(names[str(row_id)] != title for row_id, title in named.all()):
            return True
    kept = {
        "rows": (TableRow, TableRow.id),
        "columns": (TableColumn, TableColumn.id),
        "views": (TableView, TableView.id),
        "forms": (TableForm, TableForm.id),
        "tables": (BookTable, BookTable.id),
    }
    for key, (model, column) in kept.items():
        ids: list[str] = made.get(key, [])
        if not ids:
            continue
        found = await session.scalar(select(func.count()).select_from(model).where(column.in_(ids)))
        if found != len(set(ids)):
            return True
    return made.get("after") != await counts_of(session, book_id)


async def take_back(session: AsyncSession, action: BookAction) -> None:
    """Deletes what the change made. A book the change made is deleted with everything in it."""
    made = action.made
    if made.get("book"):
        await session.execute(delete(Book).where(Book.id == UUID(made["book"])))
        return
    for model, key in (
        (TableRow, "rows"),
        (TableForm, "forms"),
        (TableView, "views"),
        (TableColumn, "columns"),
        (BookTable, "tables"),
    ):
        ids = [UUID(item) for item in made.get(key, [])]
        if ids:
            await session.execute(delete(model).where(model.id.in_(ids)))
    action.state = "undone"


@router.post("/books/{book_id}/undo", status_code=204)
async def undo_last_change(
    book_id: UUID, user: CurrentUser, session: Session, tell: BookTeller
) -> None:
    book, _, _ = await find(session, Book, book_id, user.id, "member", lock=True)
    action = await last_change(session, book.id)
    if action is None or action.state == "undone":
        raise HTTPException(409, NOTHING)
    if "removed" in action.made:
        raise HTTPException(409, REMOVED)
    if await changed_since(session, book.id, action):
        raise HTTPException(409, CHANGED)
    team_id = book.team_id
    await take_back(session, action)
    await session.commit()
    tell(team_id, book_id)
