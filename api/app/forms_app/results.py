"""The results of a form app for its team: how far visitors got, a day at a time, and for each
question its counts, with the chart data the summary code makes. No answer is shown here; the
answers themselves are the rows of the table."""

from collections import defaultdict
from datetime import date, timedelta
from uuid import UUID

from fastapi import APIRouter
from pydantic import BaseModel
from sqlalchemy import select

from app.auth import CurrentUser
from app.db import Session
from app.forms_app.apps import app_of
from app.forms_app.design import columns_of_question, questions_of
from app.models import FormCount
from app.tables.shape import UTC_ZONE, columns_of
from app.tables.summary import GroupOut, MeasureIn, SummaryBody, run_summary
from app.usage import today

router = APIRouter(prefix="/api")

DAYS_SHOWN = 90
# The visitors' own words and their files are counted, not charted.
COUNTED_ONLY = frozenset({"text", "long_text", "url", "email", "phone", "file"})


class Counts(BaseModel):
    started: int
    finished: int
    answers: int
    # The questions people left at, and how many left at each, in all.
    left: dict[str, int]


class DayOut(BaseModel):
    day: date
    started: int
    finished: int
    answers: int
    left: dict[str, int]


class QuestionOut(BaseModel):
    key: str
    label: str
    kind: str
    column: UUID
    answered: int
    groups: list[GroupOut]


class FormResults(BaseModel):
    counts: Counts
    days: list[DayOut]
    questions: list[QuestionOut]


def empty_day(day: date) -> DayOut:
    return DayOut(day=day, started=0, finished=0, answers=0, left={})


@router.get("/form-apps/{app_id}/results")
async def show_results(app_id: UUID, user: CurrentUser, session: Session) -> FormResults:
    form, book, _ = await app_of(session, app_id, user.id, "viewer")
    rows = await session.execute(
        select(FormCount.day, FormCount.event, FormCount.question, FormCount.count).where(
            FormCount.form_id == form.id
        )
    )
    first_day = today() - timedelta(days=DAYS_SHOWN - 1)
    totals: dict[str, int] = defaultdict(int)
    left: dict[str, int] = defaultdict(int)
    days: dict[date, DayOut] = {}
    for day, event, question, count in rows.all():
        totals[event] += count
        if event == "left":
            left[question] += count
        if day < first_day:
            continue
        shown = days.setdefault(day, empty_day(day))
        if event == "left":
            shown.left[question] = shown.left.get(question, 0) + count
        elif event == "start":
            shown.started += count
        elif event == "finish":
            shown.finished += count
        elif event == "answer":
            shown.answers += count
    columns = {column.id: column for column in await columns_of(session, form.table_id)}
    questions: list[QuestionOut] = []
    for question in questions_of(form.design):
        column_ids = columns_of_question(question)
        for position, column_id in enumerate(column_ids):
            column = columns[UUID(column_id)]
            filled = SummaryBody(measures=[MeasureIn(measure="filled", column=column.id)])
            counted = await run_summary(
                session, book.team_id, form.table_id, list(columns.values()), filled, UTC_ZONE
            )
            groups: list[GroupOut] = []
            if question["kind"] not in COUNTED_ONLY:
                body = SummaryBody(
                    by=column.id,
                    step="day" if column.kind == "date" else None,
                    measures=[MeasureIn(measure="count")],
                )
                summary = await run_summary(
                    session, book.team_id, form.table_id, list(columns.values()), body, UTC_ZONE
                )
                groups = summary.groups
            label = question["label"]
            if question["kind"] == "matrix":
                row = question["rows"][position]
                label = f"{question['label']}: {row['label']}"
            questions.append(
                QuestionOut(
                    key=question["key"],
                    label=label,
                    kind=question["kind"],
                    column=column.id,
                    answered=sum(group.values[0] for group in counted.groups),
                    groups=groups,
                )
            )
    return FormResults(
        counts=Counts(
            started=totals["start"],
            finished=totals["finish"],
            answers=totals["answer"],
            left=dict(left),
        ),
        days=sorted(days.values(), key=lambda item: item.day),
        questions=questions,
    )
