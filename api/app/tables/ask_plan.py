"""The query a model answers for a question about a book, and the prompt that asks for it.

The prompt lists the book's tables, columns and choices by id, so the model names only those. Its
answer is read into `AskPlan` by `Ai.ask_json`; the route checks every id against the book before
running anything.
"""

import json
from datetime import date
from typing import Any
from uuid import UUID

from pydantic import BaseModel, Field

from app.ai import as_content
from app.models import BookAsk, BookTable, TableColumn
from app.tables.kinds import CHOICE_KINDS
from app.tables.query import MAX_SORTS, SortBy
from app.tables.summary import MAX_MEASURES, MeasureIn, Step

ASK_RULES = (
    "Answer one question about a book with one query, in the shape given. Use only the table, "
    "column and choice ids that the book lists. Set answerable to false when the book does not "
    "hold what the question needs, and then give no table: never guess. "
    'A filter is {"all": [...]} or {"any": [...]} of conditions, or one condition '
    '{"column": id, "op": op, "value": value}. '
    "Operators. Text: is, is_not, contains, not_contains, starts, ends. "
    "Number: =, !=, <, <=, >, >=. "
    "Date and moment: is, before, after, on_or_before, on_or_after, within (value: today, "
    "yesterday, tomorrow, last_7_days, next_7_days, last_30_days, next_30_days, this_week, "
    "this_month, this_year). Checkbox: is (value true or false). Choice and choices: any_of, "
    "none_of, and all_of for choices (value: a list of choice ids). Every kind: empty, not_empty. "
    "Dates are ISO days such as 2026-10-01. "
    "Give measures, by, split or step only when the question asks for counts, sums or groups; by "
    "and split are columns of the table. Do not filter or group on person, file, link, lookup or "
    "rollup columns."
)


class AskPlan(BaseModel):
    answerable: bool
    table: UUID | None = None
    filter: dict[str, Any] | None = None
    sort: list[SortBy] = Field(default_factory=list, max_length=MAX_SORTS)
    measures: list[MeasureIn] = Field(default_factory=list, max_length=MAX_MEASURES)
    by: UUID | None = None
    split: UUID | None = None
    step: Step | None = None


def outline_of(tables: list[tuple[BookTable, list[TableColumn]]]) -> str:
    """The book's tables and columns by id, with each kind and each choice's id and name."""
    lines: list[str] = []
    for table, columns in tables:
        lines.append(f"Table {table.id}: {table.title}")
        for column in columns:
            line = f"  Column {column.id}: {column.title}, {column.kind}"
            if column.kind in CHOICE_KINDS:
                choices = "; ".join(f"{c['id']} = {c['name']}" for c in column.options["choices"])
                line += f", choices: {choices or 'none'}"
            lines.append(line)
    return "\n".join(lines) or "The book has no tables."


def earlier_of(turns: list[BookAsk]) -> str:
    """The last questions of the person, with the query each one ran."""
    lines = [f"Question: {turn.question}\nQuery: {json.dumps(turn.plan)}" for turn in turns]
    return "\n".join(lines) or "No earlier questions."


def ask_prompt(
    text: str,
    tables: list[tuple[BookTable, list[TableColumn]]],
    history: list[BookAsk],
    today: date,
) -> str:
    return "\n\n".join(
        [
            f"{ASK_RULES} Today is {today.isoformat()}.",
            as_content("book", outline_of(tables)),
            as_content("earlier questions", earlier_of(history)),
            as_content("question", text),
        ]
    )
