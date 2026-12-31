"""Change a book in words: the model answers what to add and what to remove. What adds is made at
once. What removes is answered first, as a list with counts, and runs only on a second call with
the plan's id.

The removal goes through the same route functions that remove a table or a column by hand, so
the same checks and the same sentences apply.
"""

from typing import Any, Self
from uuid import UUID

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, Field, model_validator
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.ai import ai_for, as_content
from app.auth import CurrentUser
from app.boards.access import find
from app.config import AppSettings
from app.db import Session
from app.live_changes import BookTeller
from app.models import Book, BookAction, BookTable, TableColumn, TableRow, User
from app.tables.book_build import (
    ChangePlan,
    Made,
    Piece,
    build,
    counts_of,
    left_out_of,
    phrase,
    sentence,
)
from app.tables.columns import first_column, remove_column
from app.tables.shape import columns_of
from app.tables.tables import remove_table
from app.teams import find_team

router = APIRouter(prefix="/api")

CHANGE_TEXT = 2000
NO_PLAN = "That plan is not waiting for an answer here."
CHANGE = (
    "Change a book the person already has. Answer with the tables and forms to add, and the tables "
    "or columns to remove. A table that already exists in the book gets the columns, rows and "
    "views given for it. Use the same kinds and options as for a new book. Remove only what the "
    "request asks to remove. Make nothing else."
)


class ChangeIn(BaseModel):
    # The change in words, or the id of a removal to confirm. Not both.
    text: str | None = Field(default=None, min_length=1, max_length=CHANGE_TEXT)
    plan: UUID | None = None

    @model_validator(mode="after")
    def one_of(self) -> Self:
        if (self.text is None) == (self.plan is None):
            raise ValueError("Give the change in words, or the plan to confirm, not both.")
        return self


class ChangeOut(BaseModel):
    # What was made at once, as a sentence.
    done: str | None = None
    left_out: list[str] = Field(default_factory=list)
    # The removals waiting for a second call with this id, and what each one removes.
    plan: UUID | None = None
    remove: list[str] = Field(default_factory=list)


async def outline(session: AsyncSession, book_id: UUID) -> str:
    """The tables of the book with their columns and kinds. No values are sent."""
    tables = await session.scalars(
        select(BookTable).where(BookTable.book_id == book_id).order_by(BookTable.position)
    )
    lines = []
    for table in tables:
        columns = await columns_of(session, table.id)
        described = ", ".join(f"{column.title} ({column.kind})" for column in columns)
        lines.append(f"Table {table.title}: {described}")
    return "\n".join(lines) or "The book has no tables."


def change_prompt(book: str, text: str) -> str:
    return f"{CHANGE}\n\n{as_content('book', book)}\n\n{as_content('request', text)}"


def made_from(pieces: list[Piece]) -> Made:
    """What the saved pieces made, as the book's action keeps it."""
    made = Made()
    for piece in pieces:
        if piece.event == "table":
            made.tables.append(piece.data["id"])
        elif piece.event == "column":
            made.columns.extend(piece.data["ids"])
        elif piece.event == "view":
            made.views.append(piece.data["id"])
        elif piece.event == "form":
            made.forms.append(piece.data["id"])
        elif piece.event == "rows":
            made.rows.extend(piece.data["ids"])
    return made


async def removal_items(
    session: AsyncSession, book_id: UUID, plan: ChangePlan
) -> tuple[list[dict[str, Any]], list[str]]:
    """What the plan removes that the book holds: each with its id, label and row count. Returns
    also the sentences of what was left out, since it is not in the book or cannot go."""
    items: list[dict[str, Any]] = []
    left: list[str] = []
    for title in plan.remove_tables:
        table = await session.scalar(
            select(BookTable).where(BookTable.book_id == book_id, BookTable.title == title)
        )
        if table is None:
            left.append(f"Table {title}: is not in this book.")
            continue
        held = await session.scalar(
            select(func.count()).select_from(TableRow).where(TableRow.table_id == table.id)
        )
        items.append(
            {"kind": "table", "id": str(table.id), "label": f"table {title}", "rows": held or 0}
        )
    for gone in plan.remove_columns:
        if gone.table in plan.remove_tables:
            continue
        table = await session.scalar(
            select(BookTable).where(BookTable.book_id == book_id, BookTable.title == gone.table)
        )
        column = None
        if table is not None:
            column = await session.scalar(
                select(TableColumn).where(
                    TableColumn.table_id == table.id, TableColumn.title == gone.column
                )
            )
        if table is None or column is None:
            left.append(f"Column {gone.column}: is not in {gone.table}.")
            continue
        head = await first_column(session, table.id)
        if head is not None and head.id == column.id:
            left.append(f"Column {gone.column}: it is the name of its table.")
            continue
        held = await session.scalar(
            select(func.count())
            .select_from(TableRow)
            .where(TableRow.table_id == table.id, TableRow.cells.has_key(str(column.id)))
        )
        items.append(
            {
                "kind": "column",
                "id": str(column.id),
                "label": f"column {gone.column}",
                "rows": held or 0,
            }
        )
    return items, left


def removal_sentence(item: dict[str, Any]) -> str:
    return f"Remove {item['label']} with {phrase(item['rows'], 'row')}."


@router.post("/books/{book_id}/change")
async def change_book_in_words(
    book_id: UUID,
    body: ChangeIn,
    request: Request,
    user: CurrentUser,
    session: Session,
    settings: AppSettings,
    tell: BookTeller,
) -> ChangeOut:
    book, _, _ = await find(session, Book, book_id, user.id, "member")
    team_id = book.team_id
    if body.plan is not None:
        return await confirm_removal(session, user, team_id, book_id, body.plan, tell)
    ai = await ai_for(request, session, user, team_id)
    text = body.text or ""
    plan = await ai.ask_json(ChangePlan, change_prompt(await outline(session, book_id), text))
    left = await left_out_of(
        session,
        settings,
        team_id=team_id,
        user_id=user.id,
        book=book,
        title="",
        colour="blue",
        tables=plan.tables,
        forms=plan.forms,
        sample=False,
    )
    if left:
        retry = f"{change_prompt(await outline(session, book_id), text)}\n\n" + (
            f"These parts could not be made: {'; '.join(left)}. Answer the whole change again."
        )
        plan = await ai.ask_json(ChangePlan, retry)
    # The model may take a while: no transaction is held while it answers.
    await session.rollback()
    await find_team(session, team_id, user.id, "member", lock=True)
    book, _, _ = await find(session, Book, book_id, user.id, "member", lock=True)
    pieces = [
        piece
        async for piece in build(
            session,
            settings,
            team_id=team_id,
            user_id=user.id,
            book=book,
            title="",
            colour="blue",
            tables=plan.tables,
            forms=plan.forms,
            record=True,
            sample=False,
        )
    ]
    made = made_from(pieces)
    left_out = next(piece.data["left_out"] for piece in pieces if piece.event == "done")
    items, missing = await removal_items(session, book_id, plan)
    waiting: BookAction | None = None
    if items:
        waiting = BookAction(
            book_id=book_id,
            user_id=user.id,
            what=" ".join(removal_sentence(item) for item in items),
            state="waiting",
            made={},
            plan={"items": items},
        )
        session.add(waiting)
    await session.commit()
    tell(team_id, book_id)
    has_made = bool(made.tables or made.columns or made.views or made.forms or made.rows)
    return ChangeOut(
        done=sentence(made) if has_made else None,
        left_out=[*left_out, *missing],
        plan=waiting.id if waiting is not None else None,
        remove=[removal_sentence(item) for item in items],
    )


async def confirm_removal(
    session: AsyncSession,
    user: User,
    team_id: UUID,
    book_id: UUID,
    plan_id: UUID,
    tell: BookTeller,
) -> ChangeOut:
    """Runs a waiting removal. Each one goes through the route that removes it by hand."""
    await find_team(session, team_id, user.id, "member", lock=True)
    await find(session, Book, book_id, user.id, "member", lock=True)
    action = await session.scalar(
        select(BookAction)
        .where(
            BookAction.id == plan_id,
            BookAction.book_id == book_id,
            BookAction.state == "waiting",
        )
        .with_for_update()
    )
    if action is None:
        raise HTTPException(404, NO_PLAN)
    items: list[dict[str, Any]] = action.plan["items"]
    for item in items:
        if item["kind"] == "table":
            await remove_table(UUID(item["id"]), user, session, tell)
        else:
            await remove_column(UUID(item["id"]), user, session, tell)
    action.state = "done"
    action.made = {
        "removed": [item["label"] for item in items],
        "after": await counts_of(session, book_id),
    }
    await session.commit()
    return ChangeOut(done=f"Removed {', '.join(item['label'] for item in items)}.")
