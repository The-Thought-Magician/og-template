"""Change a book in words: the model answers what to add and what to remove. What adds is made at
once. What removes is answered first, as a list with counts, and runs only on a second call with
the plan's id.

The removal goes through the same route functions that remove a table or a column by hand, so
the same checks and the same sentences apply.
"""

import json
from typing import Any, Self
from uuid import UUID

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, Field, model_validator
from sqlalchemy import delete, func, select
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
from app.tables.columns import change_kind, drop_column, first_column
from app.tables.kinds import zone_of
from app.tables.query import rows_matching
from app.tables.shape import columns_of
from app.tables.tables import drop_table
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


# The parts of a plan that remove or change what the book holds. They are kept with the waiting
# removals, so that a second call can check them again before anything is removed.
REMOVALS = {"remove_tables", "remove_columns", "remove_rows", "change_columns"}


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


async def table_titled(session: AsyncSession, book_id: UUID, title: str) -> BookTable | None:
    return await session.scalar(
        select(BookTable).where(BookTable.book_id == book_id, BookTable.title == title)
    )


async def column_titled(session: AsyncSession, table_id: UUID, title: str) -> TableColumn | None:
    return await session.scalar(
        select(TableColumn).where(TableColumn.table_id == table_id, TableColumn.title == title)
    )


def key_of(item: dict[str, Any]) -> str:
    return json.dumps(
        [item["kind"], item["id"], item.get("filter"), item.get("to")], sort_keys=True
    )


def grew_or_gone(shown: list[dict[str, Any]], fresh: list[dict[str, Any]]) -> bool:
    """True when a removal that was shown is gone, or now takes more rows or values than it did."""
    now = {key_of(item): item["count"] for item in fresh}
    return any(key_of(item) not in now or now[key_of(item)] > item["count"] for item in shown)


async def removal_items(
    session: AsyncSession, team_id: UUID, book_id: UUID, plan: ChangePlan
) -> tuple[list[dict[str, Any]], list[str]]:
    """What the plan changes that the book holds, in the order it runs: rows, kinds, tables, then
    columns. Each item has its id, the sentence to ask with, and the sentence it is done as.
    Returns also the sentences of what was left out, since it is not in the book or cannot go."""
    rows_items: list[dict[str, Any]] = []
    kind_items: list[dict[str, Any]] = []
    column_items: list[dict[str, Any]] = []
    table_items: list[dict[str, Any]] = []
    left: list[str] = []
    removing_tables = set(plan.remove_tables)
    removing_columns = {(gone.table, gone.column) for gone in plan.remove_columns}
    for title in plan.remove_tables:
        table = await table_titled(session, book_id, title)
        if table is None:
            left.append(f"Table {title}: is not in this book.")
            continue
        held = await session.scalar(
            select(func.count()).select_from(TableRow).where(TableRow.table_id == table.id)
        )
        count = phrase(held or 0, "row")
        table_items.append(
            {
                "kind": "table",
                "id": str(table.id),
                "count": held or 0,
                "sentence": f"Remove table {title} with {count}.",
                "done": f"Removed table {title}.",
            }
        )
    for gone in plan.remove_columns:
        table = await table_titled(session, book_id, gone.table)
        if table is not None and gone.table in removing_tables:
            continue
        column = None if table is None else await column_titled(session, table.id, gone.column)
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
        count = phrase(held or 0, "row")
        column_items.append(
            {
                "kind": "column",
                "id": str(column.id),
                "count": held or 0,
                "sentence": f"Remove column {gone.column} with {count}.",
                "done": f"Removed column {gone.column}.",
            }
        )
    for gone_rows in plan.remove_rows:
        if gone_rows.table in removing_tables:
            continue
        table = await table_titled(session, book_id, gone_rows.table)
        if table is None:
            left.append(f"Rows of {gone_rows.table}: that table is not in this book.")
            continue
        try:
            matching = await rows_matching(session, team_id, table.id, gone_rows.filter)
        except HTTPException as error:
            left.append(f"Rows of {gone_rows.table}: {error.detail}")
            continue
        held = await session.scalar(select(func.count()).select_from(TableRow).where(matching))
        count = phrase(held or 0, "row")
        rows_items.append(
            {
                "kind": "rows",
                "id": str(table.id),
                "count": held or 0,
                "filter": gone_rows.filter,
                "sentence": f"Remove {count} of {gone_rows.table} that match the filter.",
                "done": f"Removed {count} of {gone_rows.table} that matched.",
            }
        )
    for changed in plan.change_columns:
        if changed.table in removing_tables:
            continue
        table = await table_titled(session, book_id, changed.table)
        column = None if table is None else await column_titled(session, table.id, changed.column)
        if table is None or column is None:
            left.append(f"Column {changed.column}: is not in {changed.table}.")
            continue
        if (changed.table, changed.column) in removing_columns:
            left.append(f"Column {changed.column}: it is being removed.")
            continue
        try:
            lost = await change_kind(
                session,
                team_id,
                column,
                changed.kind,
                changed.options,
                zone_of("UTC"),
                column.title,
                dry=True,
            )
        except HTTPException as error:
            left.append(f"Column {changed.column}: {error.detail}")
            continue
        kind_items.append(
            {
                "kind": "kind",
                "id": str(column.id),
                "count": lost,
                "to": changed.kind,
                "options": changed.options,
                "sentence": (
                    f"Change column {changed.column} to {changed.kind}, "
                    f"which loses {phrase(lost, 'value')}."
                ),
                "done": f"Changed column {changed.column} to {changed.kind}.",
            }
        )
    return rows_items + kind_items + table_items + column_items, left


async def apply_item(session: AsyncSession, team_id: UUID, item: dict[str, Any]) -> None:
    """Runs one planned change, through the same functions as the routes, without a commit."""
    target = UUID(item["id"])
    if item["kind"] == "rows":
        table = await session.get(BookTable, target)
        assert table is not None
        matching = await rows_matching(session, team_id, table.id, item["filter"])
        await session.execute(delete(TableRow).where(matching))
        return
    if item["kind"] == "kind":
        column = await session.get(TableColumn, target)
        assert column is not None
        await change_kind(
            session,
            team_id,
            column,
            item["to"],
            item["options"],
            zone_of("UTC"),
            column.title,
            dry=False,
        )
        return
    if item["kind"] == "column":
        column = await session.get(TableColumn, target)
        assert column is not None
        await drop_column(session, team_id, column)
        return
    table = await session.get(BookTable, target)
    assert table is not None
    await drop_table(session, team_id, table)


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
    # Read before the rollback below, which expires the loaded user.
    user_id = user.id
    book, _, _ = await find(session, Book, book_id, user_id, "member")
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
        user_id=user_id,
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
    await find_team(session, team_id, user_id, "member", lock=True)
    book, _, _ = await find(session, Book, book_id, user_id, "member", lock=True)
    pieces = [
        piece
        async for piece in build(
            session,
            settings,
            team_id=team_id,
            user_id=user_id,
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
    items, missing = await removal_items(session, team_id, book_id, plan)
    waiting: BookAction | None = None
    if items:
        waiting = BookAction(
            book_id=book_id,
            user_id=user_id,
            what=" ".join(item["sentence"] for item in items),
            state="waiting",
            made={},
            plan={"items": items, "removals": plan.model_dump(mode="json", include=REMOVALS)},
        )
        session.add(waiting)
    await session.commit()
    tell(team_id, book_id)
    has_made = bool(made.tables or made.columns or made.views or made.forms or made.rows)
    return ChangeOut(
        done=sentence(made) if has_made else None,
        left_out=[*left_out, *missing],
        plan=waiting.id if waiting is not None else None,
        remove=[item["sentence"] for item in items],
    )


async def confirm_removal(
    session: AsyncSession,
    user: User,
    team_id: UUID,
    book_id: UUID,
    plan_id: UUID,
    tell: BookTeller,
) -> ChangeOut:
    """Runs a waiting plan: every change in it, in one transaction, so that all of them or none
    are made. Each one goes through the same functions as the route that does it by hand."""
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
    # The rows, values and tables are counted again. When a removal takes more now than was shown,
    # nothing is removed: the list is made again with the new counts, and the person says yes to it.
    removals = ChangePlan.model_validate(action.plan["removals"])
    items, left = await removal_items(session, team_id, book_id, removals)
    if grew_or_gone(action.plan["items"], items):
        if not items:
            action.state = "done"
        action.plan = {"items": items, "removals": action.plan["removals"]}
        action.what = " ".join(item["sentence"] for item in items)
        await session.commit()
        return ChangeOut(
            left_out=left,
            plan=action.id if items else None,
            remove=[item["sentence"] for item in items],
        )
    for item in items:
        await apply_item(session, team_id, item)
    action.state = "done"
    action.made = {
        "removed": [item["done"] for item in items],
        "after": await counts_of(session, book_id),
    }
    await session.commit()
    tell(team_id, book_id)
    return ChangeOut(done=" ".join(item["done"] for item in items))
