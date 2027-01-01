"""Saves the design of a form app. A question's answer is kept in its columns of the app's table.

A new question makes its columns: one, or one per row of a matrix. A section makes none. Changing a
question's words changes only its label, and its columns keep their titles and answers. A removed
question that has answers is asked about first: its columns stay, with the answers, unless the
caller says to delete them.
"""

from dataclasses import dataclass
from typing import Any
from uuid import UUID, uuid4

from fastapi import APIRouter, HTTPException, Request
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth import CurrentUser
from app.config import AppSettings
from app.db import Session
from app.forms_app.apps import app_of
from app.forms_app.design import (
    COLUMN_KIND,
    OPTION_KINDS,
    YES_NO,
    Design,
    Placed,
    Question,
    Strict,
    canonical,
    columns_of_question,
    questions_of,
)
from app.forms_app.pending import EMAIL_OFF
from app.live_changes import BookTeller
from app.models import TableColumn, TableRow
from app.order import end_of
from app.tables.columns import COLUMNS_PER_TABLE, TAKEN, drop_column, title_taken
from app.tables.kinds import settle
from app.tables.shape import columns_of

router = APIRouter(prefix="/api")

NEEDS_CONFIRM = (
    'The question "{label}" has {count} answers. Send "confirm": true to remove it. '
    'Its columns and answers stay unless "delete_columns" is true.'
)
KIND_KEPT = "A question keeps its kind. Add a new question for another kind."
UNKNOWN_COLUMN = "Pick a column of this table."
ONCE = "Ask for each column once."
FILES_OFF = "Files are off, so there are no file questions."


class DesignChange(Strict):
    design: Design
    confirm: bool = False
    delete_columns: bool = False


@dataclass(frozen=True)
class Spec:
    """A column to make or keep: its title, its kind and its options."""

    title: str
    kind: str
    options: dict[str, Any]


def specs_for(question: Question) -> list[Spec]:
    """The columns a question needs, in order, with the kind and options each one is made with."""
    if question.kind == "section":
        return []
    kind = COLUMN_KIND.get(question.kind, question.kind)
    if question.kind == "matrix":
        options = {"choices": [choice.model_dump(mode="json") for choice in question.choices]}
        return [
            Spec(f"{question.label}: {row.label}"[:200], kind, options) for row in question.rows
        ]
    if question.kind == "yes_no":
        return [Spec(question.label, kind, {"choices": YES_NO})]
    if question.kind in OPTION_KINDS:
        options = {"choices": [choice.model_dump(mode="json") for choice in question.choices]}
        return [Spec(question.label, kind, options)]
    return [Spec(question.label, kind, {})]


async def answers_in(session: AsyncSession, table_id: UUID, column_id: UUID) -> int:
    held = await session.scalar(
        select(func.count()).where(
            TableRow.table_id == table_id, TableRow.cells.has_key(str(column_id))
        )
    )
    return held or 0


def settled(kind: str, raw: dict[str, Any], current: dict[str, Any] | None) -> dict[str, Any]:
    try:
        return settle(kind, raw, current)
    except ValueError as error:
        raise HTTPException(422, str(error)) from None


async def column_at(
    session: AsyncSession,
    table_id: UUID,
    columns: dict[UUID, TableColumn],
    wanted: UUID | None,
    spec: Spec,
) -> TableColumn:
    """The column named, or a new one for this spec. A named column keeps its kind and title."""
    if wanted is None:
        held = await session.scalar(select(func.count()).where(TableColumn.table_id == table_id))
        if (held or 0) >= COLUMNS_PER_TABLE:
            raise HTTPException(409, f"A table holds {COLUMNS_PER_TABLE} columns.")
        if await title_taken(session, table_id, spec.title):
            raise HTTPException(409, TAKEN)
        column = TableColumn(
            id=uuid4(),
            table_id=table_id,
            title=spec.title,
            kind=spec.kind,
            options=settled(spec.kind, spec.options, None),
            position=await end_of(session, TableColumn, TableColumn.table_id == table_id),
        )
        session.add(column)
        await session.flush()
        return column
    column = columns.get(wanted)
    if column is None:
        raise HTTPException(422, UNKNOWN_COLUMN)
    if column.kind != spec.kind:
        raise HTTPException(422, KIND_KEPT)
    column.options = settled(spec.kind, spec.options, column.options)
    return column


async def place(
    session: AsyncSession,
    table_id: UUID,
    columns: dict[UUID, TableColumn],
    question: Question,
    stored: dict[str, Any] | None,
) -> Placed:
    """Where a question's answer goes: the columns it had, unless it names others."""
    if stored is not None and stored["kind"] != question.kind:
        raise HTTPException(422, KIND_KEPT)
    if question.kind == "section":
        return Placed(None, [])
    spec_list = specs_for(question)
    if question.kind == "matrix":
        kept = {
            row["label"].casefold(): UUID(row["column"]) for row in (stored or {}).get("rows", [])
        }
        rows: list[UUID] = []
        for row, spec in zip(question.rows, spec_list, strict=True):
            wanted = row.column or kept.get(row.label.casefold())
            column = await column_at(session, table_id, columns, wanted, spec)
            rows.append(column.id)
        return Placed(None, rows)
    wanted = question.column or (
        UUID(stored["column"]) if stored is not None and stored["column"] else None
    )
    column = await column_at(session, table_id, columns, wanted, spec_list[0])
    return Placed(column.id, [])


def stored_columns(stored: dict[str, Any]) -> list[UUID]:
    return [UUID(column) for column in columns_of_question(stored)]


def fields_of(asked: list[Question], placed: dict[str, Placed]) -> list[dict[str, Any]]:
    """What a form asks, one field for each column: a matrix has one for each row."""
    fields: list[dict[str, Any]] = []
    for question in asked:
        found = placed[question.key]
        if question.kind == "matrix":
            pairs = [
                (column_id, f"{question.label}: {row.label}")
                for column_id, row in zip(found.rows, question.rows, strict=True)
            ]
        elif found.column is not None:
            pairs = [(found.column, question.label)]
        else:
            pairs = []
        for column_id, label in pairs:
            fields.append(
                {
                    "column": str(column_id),
                    "label": label,
                    "help": question.help,
                    "required": question.required,
                }
            )
    return fields


@router.post("/form-apps/{app_id}/design", status_code=204)
async def change_design(
    app_id: UUID,
    body: DesignChange,
    request: Request,
    user: CurrentUser,
    session: Session,
    settings: AppSettings,
    tell: BookTeller,
) -> None:
    form, book, _ = await app_of(session, app_id, user.id, "member", lock=True)
    asked = [question for page in body.design.pages for question in page.questions]
    if settings.storage_provider is None and any(question.kind == "file" for question in asked):
        raise HTTPException(422, FILES_OFF)
    if body.design.one_answer_an_email and request.app.state.email is None:
        raise HTTPException(422, EMAIL_OFF)
    columns = {column.id: column for column in await columns_of(session, form.table_id)}
    stored = {question["key"]: question for question in questions_of(form.design)}
    placed: dict[str, Placed] = {}
    used: set[UUID] = set()
    for question in asked:
        found = await place(session, form.table_id, columns, question, stored.get(question.key))
        for column_id in [found.column, *found.rows]:
            if column_id is None:
                continue
            if column_id in used:
                raise HTTPException(422, ONCE)
            used.add(column_id)
        placed[question.key] = found
    # A column that no question asks now: a removed question, or a removed matrix row.
    gone = [
        column_id
        for question in stored.values()
        for column_id in stored_columns(question)
        if column_id not in used
    ]
    if not body.confirm:
        for column_id in gone:
            count = await answers_in(session, form.table_id, column_id)
            if count:
                raise HTTPException(
                    409, NEEDS_CONFIRM.format(label=columns[column_id].title, count=count)
                )
    form.fields = fields_of(asked, placed)
    form.design = canonical(body.design, placed)
    await session.flush()
    if body.delete_columns:
        for column_id in gone:
            await drop_column(session, book.team_id, columns[column_id])
    await session.commit()
    tell(book.team_id, book.id)
