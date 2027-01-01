"""Answers to a form app. Each question's columns are checked as a member's cells are, and a scale,
a ranking and a matrix have their own rules on top of that."""

from datetime import date
from decimal import Decimal, InvalidOperation
from typing import Any
from uuid import UUID

from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.forms_app.apps import NAME
from app.forms_app.design import columns_of_question, questions_of
from app.forms_app.logic import normal, reached_keys
from app.models import TableColumn
from app.tables.kinds import Scope, check
from app.tables.shape import columns_of

UNKNOWN_FIELD = "Pick a field of this form."
SCALE = "Use a whole number from 0 to 10."
RANKING = "Put each choice in order, once each."
# The questions whose first answer names a row: a name, an email or a text.
TEXT_ANSWERS = frozenset({"text", "long_text", "email"})


def choice_ids_of(columns: dict[str, TableColumn]) -> dict[str, set[str]]:
    """The choice ids of each column, for the rules that name them."""
    return {
        column_id: {str(choice["id"]) for choice in column.options.get("choices", [])}
        for column_id, column in columns.items()
    }


def scale_ok(stored: object) -> None:
    """A scale answer is a whole number from 0 to 10."""
    try:
        number = Decimal(str(stored))
    except InvalidOperation:
        raise ValueError(SCALE) from None
    if number != number.to_integral_value() or not 0 <= number <= 10:
        raise ValueError(SCALE)


def ranking_ok(stored: object, choices: list[dict[str, str]]) -> None:
    """A ranking puts every choice of its question in an order, each once."""
    if not isinstance(stored, list) or sorted(stored) != sorted(choice["id"] for choice in choices):
        raise ValueError(RANKING)


def first_text(design: dict[str, Any], kept: dict[str, object]) -> str | None:
    """The first text answer of the form, in order, or None when no text question was answered."""
    for question in questions_of(design):
        if question["kind"] in TEXT_ANSWERS and question["column"] in kept:
            return str(kept[question["column"]])
    return None


async def with_answer_cell(
    session: AsyncSession,
    table_id: UUID,
    design: dict[str, Any],
    kept: dict[str, object],
    day: date,
) -> dict[str, object]:
    """The answers with the Answer column of a form app filled: its first text answer, or else the
    day, so that the rows can be told apart. Nothing is added when the table has no such column."""
    column = await session.scalar(
        select(TableColumn.id).where(TableColumn.table_id == table_id, TableColumn.title == NAME)
    )
    if column is None:
        return kept
    return {**kept, str(column): first_text(design, kept) or day.isoformat()}


async def checked_answers(
    session: AsyncSession,
    design: dict[str, Any],
    table_id: UUID,
    cells: dict[str, object],
    scope: Scope,
) -> tuple[dict[str, object], str | None]:
    """What each column stores, and the first email given, which is the address of the answer."""
    questions = questions_of(design)
    columns = {str(column.id): column for column in await columns_of(session, table_id)}
    asked = {column_id for question in questions for column_id in columns_of_question(question)}
    if any(key not in asked for key in cells):
        raise HTTPException(422, UNKNOWN_FIELD)
    reached = reached_keys(design, cells, choice_ids_of(columns))
    kept: dict[str, object] = {}
    address: str | None = None
    for question in questions:
        if question["key"] not in reached:
            continue
        for column_id in columns_of_question(question):
            column = columns[column_id]
            try:
                stored = await check(scope, column, cells.get(column_id))
                if question["kind"] == "scale" and stored is not None:
                    scale_ok(stored)
                if question["kind"] == "ranking" and stored is not None:
                    ranking_ok(stored, column.options["choices"])
            except ValueError as error:
                raise HTTPException(422, f"{column.title}: {error}") from None
            if stored is None:
                if question["required"]:
                    raise HTTPException(422, f"{column.title} is required.")
                continue
            kept[column_id] = stored
            if column.kind == "email" and address is None:
                address = str(stored)
    return kept, address


async def quiz_result(
    session: AsyncSession, design: dict[str, Any], table_id: UUID, cells: dict[str, object]
) -> tuple[int, int, dict[str, str] | None] | None:
    """A quiz's score: the right answers among the questions reached, how many had a right answer,
    and the right answers themselves when the maker shows them. None when the form is not a quiz."""
    if not design.get("quiz"):
        return None
    columns = {str(column.id): column for column in await columns_of(session, table_id)}
    ids = choice_ids_of(columns)
    reached = reached_keys(design, cells, ids)
    score = 0
    out_of = 0
    right: dict[str, str] = {}
    for question in questions_of(design):
        if question["key"] not in reached or question.get("correct") is None:
            continue
        out_of += 1
        column_id = question["column"]
        # The right answer is stored as an id, and shown as its name.
        names = {
            str(choice["id"]): choice["name"] for choice in columns[column_id].options["choices"]
        }
        right[question["key"]] = names.get(question["correct"], "")
        given = normal(question["kind"], cells.get(column_id), ids[column_id])
        if given == question["correct"]:
            score += 1
    return score, out_of, right if design.get("quiz_answers") else None
