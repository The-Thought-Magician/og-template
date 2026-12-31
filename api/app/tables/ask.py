"""Ask your data: a question about a book, in words, answered by one query.

The model answers a query in the shapes of the query and summary routes. Our code runs it and does
all the counting. Rows go to the model to write the sentence only when the team's owner turned that
on; otherwise our code writes the sentence. Each person keeps their last five questions, for them
only.
"""

from dataclasses import dataclass
from datetime import datetime
from typing import Any
from uuid import UUID
from zoneinfo import ZoneInfo

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, Field
from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.ai import Ai, ai_for, as_content
from app.auth import CurrentUser
from app.boards.access import find
from app.db import Session
from app.models import Book, BookAsk, BookTable, TableColumn, TableView, Team
from app.tables.ask_plan import AskPlan, ask_prompt
from app.tables.ask_words import draft_of, how_of, measure_label
from app.tables.book_build import phrase
from app.tables.export import Names, as_text, choices_of
from app.tables.kinds import zone_of
from app.tables.query import PAGE, QueryBody, guarded, run
from app.tables.reads import Context, family
from app.tables.shape import RowOut, columns_of, context_for, context_of
from app.tables.summary import MeasureIn, SummaryBody, SummaryOut, run_summary
from app.teams import NOT_FOUND, find_team

router = APIRouter(prefix="/api")

ASK_TEXT = 1000
HISTORY = 5
CANNOT = "This book cannot answer that."
# A person's name or an address is not sent to the model: person and file cells are left out, and
# so are the columns of an email address or a phone number, which are not sent at all.
HIDDEN_FROM_AI = frozenset({"person", "file"})
NEVER_SENT = frozenset({"email", "phone"})
SENTENCE_RULES = (
    "Write one plain sentence that answers the question from the rows below. The number of "
    "matching rows is {total}. Say only what the rows show. If they do not answer the question, "
    "say so."
)


class AskIn(BaseModel):
    text: str = Field(min_length=1, max_length=ASK_TEXT)
    zone: str = "UTC"


class Sentence(BaseModel):
    sentence: str = Field(min_length=1, max_length=600)


class AiRowsIn(BaseModel):
    on: bool


class Reading(BaseModel):
    """What the query shows: the sentence, the number, the rows or groups, and the query in
    words."""

    sentence: str
    table: UUID | None = None
    number: Any = None
    rows: list[RowOut] = Field(default_factory=list)
    groups: SummaryOut | None = None
    by: UUID | None = None
    split: UUID | None = None
    labels: list[str] = Field(default_factory=list)
    how: list[str] = Field(default_factory=list)
    draft: dict[str, Any] = Field(default_factory=lambda: {"filter": {"all": []}, "sort": []})


class AskOut(Reading):
    id: UUID


class TurnOut(BaseModel):
    id: UUID
    question: str
    sentence: str
    created_at: datetime


@dataclass(frozen=True)
class Found:
    """A read query and what the sentence needs: the rows as text when the model may read them."""

    reading: Reading
    plan: dict[str, Any]
    words: list[str]
    total: int
    rows_text: str | None


def rows_text(columns: list[TableColumn], ctx: Context, rows: list[RowOut], zone: ZoneInfo) -> str:
    """The rows as lines of `title: value` cells, without the cells a person's name would show."""
    names = Names(people={}, choices=choices_of(columns))
    shown = [(column, family(column, ctx)) for column in columns]
    shown = [
        (column, value_family)
        for column, value_family in shown
        if value_family not in HIDDEN_FROM_AI
    ]
    lines: list[str] = []
    for row in rows:
        cells: list[str] = []
        for column, value_family in shown:
            value = row.cells.get(str(column.id))
            cells.append(f"{column.title}: {as_text(column, value_family, value, names, zone)}")
        lines.append("; ".join(cells))
    return "\n".join(lines) or "No row matches."


async def book_tables(
    session: AsyncSession, book_id: UUID
) -> list[tuple[BookTable, list[TableColumn], list[TableColumn]]]:
    """Each table with its columns, and the columns the model may see: not the email and phone
    columns, and not the ones hidden in the table's first view."""
    tables = await session.scalars(
        select(BookTable)
        .where(BookTable.book_id == book_id)
        .order_by(BookTable.position, BookTable.id)
    )
    found: list[tuple[BookTable, list[TableColumn], list[TableColumn]]] = []
    for table in tables:
        columns = await columns_of(session, table.id)
        first = await session.scalar(
            select(TableView)
            .where(TableView.table_id == table.id)
            .order_by(TableView.position, TableView.id)
            .limit(1)
        )
        hidden = set(first.options.get("hidden", [])) if first is not None else set()
        sent = [
            column
            for column in columns
            if column.kind not in NEVER_SENT and str(column.id) not in hidden
        ]
        found.append((table, columns, sent))
    return found


def named_ids(plan: AskPlan) -> set[str]:
    """Every column id the plan names: in its filter, its sorts, its measures, by and split."""
    found: set[str] = set()

    def walk(node: object) -> None:
        if isinstance(node, dict):
            if "column" in node:
                found.add(str(node["column"]))
            for value in node.values():
                walk(value)
        elif isinstance(node, list):
            for value in node:
                walk(value)

    walk(plan.filter)
    found.update(str(item.column) for item in plan.sort)
    found.update(str(item.column) for item in plan.measures if item.column is not None)
    for column in (plan.by, plan.split):
        if column is not None:
            found.add(str(column))
    return found


async def recent(session: AsyncSession, book_id: UUID, user_id: UUID) -> list[BookAsk]:
    found = await session.scalars(
        select(BookAsk)
        .where(BookAsk.book_id == book_id, BookAsk.user_id == user_id)
        .order_by(BookAsk.created_at, BookAsk.id)
    )
    return list(found)


async def read_answer(
    session: AsyncSession,
    team_id: UUID,
    table: BookTable,
    columns: list[TableColumn],
    plan: AskPlan,
    zone_name: str,
    sent: list[TableColumn],
    reads_rows: bool,
) -> Found:
    """Runs the plan with the query and summary routes' code, then writes the sentence our way.

    Everything that is read from the session is copied out before the transaction ends, so the
    model is never asked while a transaction is open.
    """
    zone = zone_of(zone_name)
    query_body = QueryBody(filter=plan.filter, sort=plan.sort, limit=PAGE, zone=zone_name)
    query = await guarded(
        session, lambda: run(session, team_id, table.id, columns, query_body, zone)
    )
    summary: SummaryOut | None = None
    if plan.measures or plan.by or plan.split:
        summary_body = SummaryBody(
            filter=plan.filter,
            by=plan.by,
            split=plan.split,
            step=plan.step,
            measures=plan.measures or [MeasureIn(measure="count")],
            zone=zone_name,
        )
        summary = await guarded(
            session, lambda: run_summary(session, team_id, table.id, columns, summary_body, zone)
        )
    context = await context_for(session, table.id, zone)
    by_id = {str(column.id): column for column in columns}
    title = table.title
    table_id = table.id
    words = how_of(title, plan, by_id, context)
    text = rows_text(sent, context, query.rows, zone) if reads_rows else None
    # The measure names read the columns, so they are made before the rollback expires them.
    labels: list[str] = []
    if summary is not None:
        labels = [
            measure_label(item, by_id) for item in plan.measures or [MeasureIn(measure="count")]
        ]
    await session.rollback()

    if summary is None:
        number: Any = query.total
        sentence = f"Found {phrase(query.total, 'row')} in {title}."
    else:
        if plan.by is None and plan.split is None:
            number = summary.groups[0].values[0]
            sentence = f"{labels[0]} in {title}: {number}."
        else:
            number = summary.total
            groups = phrase(len(summary.groups) + summary.more, "group")
            sentence = f"Found {phrase(summary.total, 'row')} in {title}, in {groups}."
    reading = Reading(
        sentence=sentence,
        table=table_id,
        number=number,
        rows=[] if summary is not None else query.rows,
        groups=summary,
        by=plan.by,
        split=plan.split,
        labels=labels,
        how=words,
        draft=draft_of(plan.filter, plan),
    )
    return Found(
        reading=reading,
        plan=plan.model_dump(mode="json"),
        words=words,
        total=query.total,
        rows_text=text,
    )


async def written_sentence(ai: Ai, text: str, found: Found, ours: str) -> str:
    """The sentence the model writes from the rows. When the model cannot, ours stands."""
    prompt = "\n\n".join(
        [
            SENTENCE_RULES.format(total=found.total),
            as_content("question", text),
            as_content("query", "\n".join(found.words)),
            as_content("rows", found.rows_text or ""),
        ]
    )
    try:
        written = await ai.ask_json(Sentence, prompt)
    except HTTPException:
        return ours
    return written.sentence


async def keep(
    session: AsyncSession,
    book_id: UUID,
    user_id: UUID,
    question: str,
    sentence: str,
    plan: dict[str, Any],
) -> UUID:
    """Keeps the question for its person, and drops all but the last five of theirs in the book."""
    turn = BookAsk(
        book_id=book_id, user_id=user_id, question=question, sentence=sentence, plan=plan
    )
    session.add(turn)
    await session.flush()
    oldest = (
        select(BookAsk.id)
        .where(BookAsk.book_id == book_id, BookAsk.user_id == user_id)
        .order_by(BookAsk.created_at.desc(), BookAsk.id.desc())
        .offset(HISTORY)
    )
    await session.execute(delete(BookAsk).where(BookAsk.id.in_(oldest)))
    await session.commit()
    return turn.id


@router.post("/books/{book_id}/ask")
async def ask_book(
    book_id: UUID, body: AskIn, request: Request, user: CurrentUser, session: Session
) -> AskOut:
    book, _, _ = await find(session, Book, book_id, user.id, "viewer")
    user_id, team_id = user.id, book.team_id
    ai = await ai_for(request, session, user, team_id)
    team = await session.get(Team, team_id)
    assert team is not None, "a book's team always exists"
    reads_rows = team.ai_reads_rows
    tables = await book_tables(session, book_id)
    context = context_of(
        [column for _, columns, _ in tables for column in columns], zone_of(body.zone)
    )
    history = await recent(session, book_id, user_id)
    # The model may take a while: no transaction is held while it answers.
    await session.commit()
    outline = [(table, sent) for table, _, sent in tables]
    plan = await ai.ask_json(AskPlan, ask_prompt(body.text, outline, history, context.today))
    chosen = next((item for item in tables if plan.answerable and item[0].id == plan.table), None)
    found = Found(reading=Reading(sentence=CANNOT), plan={}, words=[], total=0, rows_text=None)
    # The model names only the columns the book lists to it; any other id is not answered.
    if chosen is not None and named_ids(plan) <= {str(column.id) for column in chosen[2]}:
        table, columns, sent = chosen
        try:
            found = await read_answer(
                session, team_id, table, columns, plan, body.zone, sent, reads_rows
            )
        except HTTPException as error:
            await session.rollback()
            found = Found(
                reading=Reading(sentence=f"{CANNOT} {error.detail}"),
                plan={},
                words=[],
                total=0,
                rows_text=None,
            )
    sentence = found.reading.sentence
    if found.rows_text is not None:
        sentence = await written_sentence(ai, body.text, found, sentence)
    turn = await keep(session, book_id, user_id, body.text, sentence, found.plan)
    return AskOut(id=turn, **{**found.reading.model_dump(), "sentence": sentence})


@router.get("/books/{book_id}/asks")
async def asks(book_id: UUID, user: CurrentUser, session: Session) -> list[TurnOut]:
    book, _, _ = await find(session, Book, book_id, user.id, "viewer")
    turns = await recent(session, book.id, user.id)
    return [
        TurnOut(
            id=turn.id, question=turn.question, sentence=turn.sentence, created_at=turn.created_at
        )
        for turn in turns
    ]


@router.delete("/books/{book_id}/asks/{turn_id}", status_code=204)
async def delete_ask(turn_id: UUID, book_id: UUID, user: CurrentUser, session: Session) -> None:
    """Deletes one of the person's own questions. Someone else's or an unknown one is not found."""
    book, _, _ = await find(session, Book, book_id, user.id, "viewer")
    turn = await session.scalar(
        select(BookAsk).where(
            BookAsk.id == turn_id, BookAsk.book_id == book.id, BookAsk.user_id == user.id
        )
    )
    if turn is None:
        raise HTTPException(404, NOT_FOUND)
    await session.delete(turn)
    await session.commit()


@router.delete("/books/{book_id}/asks", status_code=204)
async def clear_asks(book_id: UUID, user: CurrentUser, session: Session) -> None:
    book, _, _ = await find(session, Book, book_id, user.id, "viewer")
    await session.execute(
        delete(BookAsk).where(BookAsk.book_id == book.id, BookAsk.user_id == user.id)
    )
    await session.commit()


@router.post("/teams/{team_id}/ai-reads-rows", status_code=204)
async def set_ai_reads_rows(
    team_id: UUID, body: AiRowsIn, user: CurrentUser, session: Session
) -> None:
    team, _ = await find_team(session, team_id, user.id, "owner", lock=True)
    team.ai_reads_rows = body.on
    await session.commit()
