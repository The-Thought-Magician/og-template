"""Saves the design of a form app. Each question has a column of the app's table.

A new question makes its column. Changing a question's words changes only its label, and its column
keeps its title and its answers. A removed question that has answers is asked about first: its
column stays, with the answers, unless the caller says to delete it.
"""

from typing import Any
from uuid import UUID, uuid4

from fastapi import APIRouter, HTTPException
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth import CurrentUser
from app.db import Session
from app.forms_app.apps import app_of
from app.forms_app.design import Design, Question, Strict, canonical, questions_of
from app.live_changes import BookTeller
from app.models import TableColumn, TableRow
from app.order import end_of
from app.tables.columns import COLUMNS_PER_TABLE, TAKEN, drop_column, title_taken
from app.tables.kinds import CHOICE_KINDS, settle
from app.tables.shape import columns_of

router = APIRouter(prefix="/api")

NEEDS_CONFIRM = (
    'The question "{label}" has {count} answers. Send "confirm": true to remove it. '
    'Its column and answers stay unless "delete_columns" is true.'
)
KIND_KEPT = "A question keeps its kind. Add a new question for another kind."
UNKNOWN_COLUMN = "Pick a column of this table."
ONCE = "Ask for each column once."


class DesignChange(Strict):
    design: Design
    confirm: bool = False
    delete_columns: bool = False


async def answers_in(session: AsyncSession, table_id: UUID, column_id: UUID) -> int:
    held = await session.scalar(
        select(func.count()).where(
            TableRow.table_id == table_id, TableRow.cells.has_key(str(column_id))
        )
    )
    return held or 0


def options_for(question: Question) -> dict[str, Any]:
    if question.kind in CHOICE_KINDS:
        return {"choices": [choice.model_dump(mode="json") for choice in question.choices]}
    return {}


def settled(question: Question, current: dict[str, Any] | None) -> dict[str, Any]:
    try:
        return settle(question.kind, options_for(question), current)
    except ValueError as error:
        raise HTTPException(422, str(error)) from None


async def new_column(session: AsyncSession, table_id: UUID, question: Question) -> TableColumn:
    held = await session.scalar(select(func.count()).where(TableColumn.table_id == table_id))
    if (held or 0) >= COLUMNS_PER_TABLE:
        raise HTTPException(409, f"A table holds {COLUMNS_PER_TABLE} columns.")
    if await title_taken(session, table_id, question.label):
        raise HTTPException(409, TAKEN)
    column = TableColumn(
        id=uuid4(),
        table_id=table_id,
        title=question.label,
        kind=question.kind,
        options=settled(question, None),
        position=await end_of(session, TableColumn, TableColumn.table_id == table_id),
    )
    session.add(column)
    await session.flush()
    return column


async def column_for(
    session: AsyncSession,
    table_id: UUID,
    columns: dict[UUID, TableColumn],
    question: Question,
    stored: dict[str, Any] | None,
) -> TableColumn:
    """The column a question asks: the one it names, else the one it had, else a new one."""
    wanted = question.column or (UUID(stored["column"]) if stored is not None else None)
    if wanted is None:
        return await new_column(session, table_id, question)
    column = columns.get(wanted)
    if column is None:
        raise HTTPException(422, UNKNOWN_COLUMN)
    if column.kind != question.kind:
        raise HTTPException(422, KIND_KEPT)
    column.options = settled(question, column.options)
    return column


@router.post("/form-apps/{app_id}/design", status_code=204)
async def change_design(
    app_id: UUID, body: DesignChange, user: CurrentUser, session: Session, tell: BookTeller
) -> None:
    form, book, _ = await app_of(session, app_id, user.id, "member", lock=True)
    columns = {column.id: column for column in await columns_of(session, form.table_id)}
    stored = {question["key"]: question for question in questions_of(form.design)}
    asked = [question for page in body.design.pages for question in page.questions]
    asked_keys = {question.key for question in asked}
    gone = [question for key, question in stored.items() if key not in asked_keys]
    if not body.confirm:
        for question in gone:
            count = await answers_in(session, form.table_id, UUID(question["column"]))
            if count:
                raise HTTPException(409, NEEDS_CONFIRM.format(label=question["label"], count=count))
    found: dict[str, UUID] = {}
    used: set[UUID] = set()
    for question in asked:
        column = await column_for(
            session, form.table_id, columns, question, stored.get(question.key)
        )
        if column.id in used:
            raise HTTPException(422, ONCE)
        used.add(column.id)
        found[question.key] = column.id
    form.fields = [
        {
            "column": str(found[question.key]),
            "label": question.label,
            "help": question.help,
            "required": question.required,
        }
        for question in asked
    ]
    form.design = canonical(body.design, found)
    await session.flush()
    if body.delete_columns:
        for question in gone:
            column_id = UUID(question["column"])
            if column_id not in used:
                await drop_column(session, book.team_id, columns[column_id])
    await session.commit()
    tell(book.team_id, book.id)
