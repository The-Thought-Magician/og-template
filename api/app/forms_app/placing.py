"""Places a design's questions in a form app's table: each question gets its columns, and each
column is checked when it is made or kept. Used when a form app is made and when its design is
saved.

A question's answer is kept in its columns: one for most kinds, one per row of a matrix, none for a
section. A new question makes its columns. A question keeps the columns it had, unless it names
others. A column that no question asks now is reported, so that the caller can ask about it.
"""

from dataclasses import dataclass
from typing import Any
from uuid import UUID, uuid4

from fastapi import HTTPException, Request
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import Settings
from app.forms_app.design import (
    CHOICE_SOURCES,
    COLUMN_KIND,
    OPTION_KINDS,
    RULE_VALUE,
    YES_NO,
    Design,
    Placed,
    Question,
    canonical,
    columns_of_question,
    questions_of,
)
from app.forms_app.pending import EMAIL_OFF
from app.inputs import TITLE_LENGTH
from app.models import TableColumn, TableRow
from app.order import end_of
from app.tables.columns import COLUMNS_PER_TABLE, title_taken
from app.tables.kinds import settle

KIND_KEPT = "A question keeps its kind. Add a new question for another kind."
UNKNOWN_COLUMN = "Pick a column of this table."
ONCE = "Ask for each column once."
FILES_OFF = "Files are off, so there are no file questions."
RIGHT_PICK = "Pick the right answer from the choices."
CHOICE_GONE = 'The choice "{name}" is used by a rule or a right answer of "{label}".'


@dataclass(frozen=True)
class Spec:
    """A column to make or keep: its title, its kind and its options."""

    title: str
    kind: str
    options: dict[str, Any]


@dataclass(frozen=True)
class Saved:
    """A design as it is stored, the fields it asks, and the columns no question asks now."""

    design: dict[str, Any]
    fields: list[dict[str, Any]]
    gone: list[UUID]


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


async def free_title(session: AsyncSession, table_id: UUID, title: str) -> str:
    """The title, or it with " 2", " 3" and so on after it: the first that no column has."""
    candidate = title
    number = 1
    while await title_taken(session, table_id, candidate):
        number += 1
        candidate = f"{title[: TITLE_LENGTH - len(str(number)) - 1]} {number}"
    return candidate


def settled(kind: str, raw: dict[str, Any], current: dict[str, Any] | None) -> dict[str, Any]:
    try:
        return settle(kind, raw, current)
    except ValueError as error:
        raise HTTPException(422, str(error)) from None


async def answers_in(session: AsyncSession, table_id: UUID, column_id: UUID) -> int:
    held = await session.scalar(
        select(func.count()).where(
            TableRow.table_id == table_id, TableRow.cells.has_key(str(column_id))
        )
    )
    return held or 0


def with_ids(options: dict[str, Any], current: dict[str, Any]) -> dict[str, Any]:
    """Choices sent without an id keep the id of the choice with their name, so that a yes/no
    question keeps its choices, and the answers and rules that name them."""
    if "choices" not in options:
        return options
    ids = {choice["name"].casefold(): choice["id"] for choice in current.get("choices", [])}
    choices = [
        {**choice, "id": choice.get("id") or ids.get(choice["name"].casefold())}
        for choice in options["choices"]
    ]
    return {**options, "choices": choices}


def choice_id(
    columns: dict[UUID, TableColumn],
    before: dict[UUID, list[dict[str, Any]]],
    source: dict[str, Any],
    word: str,
    problem: str,
) -> str:
    """The id of the choice a rule or a right answer names: by its id, or its name as it was stored
    and then as it is sent. A choice that is no longer in its question is refused."""
    column_id = UUID(source["column"])
    now = columns[column_id].options.get("choices", [])
    for choices in (before.get(column_id, []), now):
        for choice in choices:
            if choice["id"] == word or choice["name"].casefold() == word.casefold():
                if any(kept["id"] == choice["id"] for kept in now):
                    return str(choice["id"])
                raise HTTPException(
                    422, CHOICE_GONE.format(name=choice["name"], label=source["label"])
                )
    raise HTTPException(422, problem)


def choice_refs(
    stored: dict[str, Any],
    columns: dict[UUID, TableColumn],
    before: dict[UUID, list[dict[str, Any]]],
) -> None:
    """Each rule and right answer of the stored design names its choice by id."""
    by_key = {question["key"]: question for question in questions_of(stored)}
    for question in by_key.values():
        if question["kind"] in CHOICE_SOURCES:
            for rule in question["logic"]:
                problem = RULE_VALUE.format(value=rule["value"])
                rule["value"] = choice_id(columns, before, question, rule["value"], problem)
            if question["correct"] is not None:
                question["correct"] = choice_id(
                    columns, before, question, question["correct"], RIGHT_PICK
                )
        if question["show_when"] is not None:
            source = by_key[question["show_when"]["question"]]
            if source["kind"] in CHOICE_SOURCES:
                rule = question["show_when"]
                problem = RULE_VALUE.format(value=rule["value"])
                rule["value"] = choice_id(columns, before, source, rule["value"], problem)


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
        column = TableColumn(
            id=uuid4(),
            table_id=table_id,
            title=await free_title(session, table_id, spec.title),
            kind=spec.kind,
            options=settled(spec.kind, spec.options, None),
            position=await end_of(session, TableColumn, TableColumn.table_id == table_id),
        )
        session.add(column)
        await session.flush()
        columns[column.id] = column
        return column
    column = columns.get(wanted)
    if column is None:
        raise HTTPException(422, UNKNOWN_COLUMN)
    if column.kind != spec.kind:
        raise HTTPException(422, KIND_KEPT)
    column.options = settled(spec.kind, with_ids(spec.options, column.options), column.options)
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


def stored_columns(stored: dict[str, Any]) -> list[UUID]:
    return [UUID(column) for column in columns_of_question(stored)]


async def place_design(
    session: AsyncSession,
    table_id: UUID,
    design: Design,
    stored: dict[str, dict[str, Any]],
    columns: dict[UUID, TableColumn],
) -> Saved:
    """Places each question of the design. `stored` is the design's questions as they were, by key,
    and `columns` the table's columns by id. Nothing is committed here."""
    asked = [question for page in design.pages for question in page.questions]
    # The choices as they were, so that a rule can still name a choice by the name it had.
    before = {
        column_id: list(column.options.get("choices", [])) for column_id, column in columns.items()
    }
    placed: dict[str, Placed] = {}
    used: set[UUID] = set()
    for question in asked:
        found = await place(session, table_id, columns, question, stored.get(question.key))
        for column_id in [found.column, *found.rows]:
            if column_id is None:
                continue
            if column_id in used:
                raise HTTPException(422, ONCE)
            used.add(column_id)
        placed[question.key] = found
    gone = [
        column_id
        for question in stored.values()
        for column_id in stored_columns(question)
        if column_id not in used
    ]
    await session.flush()
    saved = canonical(design, placed)
    choice_refs(saved, columns, before)
    return Saved(saved, fields_of(asked, placed), gone)


def check_gates(request: Request, settings: Settings, design: Design) -> None:
    """Refuses a design that needs a feature that is off here: files, or email for one answer an
    email."""
    asked = [question for page in design.pages for question in page.questions]
    if settings.storage_provider is None and any(question.kind == "file" for question in asked):
        raise HTTPException(422, FILES_OFF)
    if design.one_answer_an_email and request.app.state.email is None:
        raise HTTPException(422, EMAIL_OFF)


def questions_by_key(stored: dict[str, Any]) -> dict[str, dict[str, Any]]:
    return {question["key"]: question for question in questions_of(stored)}
