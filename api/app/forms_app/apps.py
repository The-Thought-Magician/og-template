"""Form apps: a form with its own table, made in the team's book "Form answers".

A form app is a TableForm with a design. Its answers are the rows of its table, so filters, charts,
CSV, history and automations work on them. The public link, the limits and the answers are those of
any form (see app/tables/form_send).
"""

from datetime import datetime
from typing import Any, Literal
from uuid import UUID, uuid4

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, model_validator
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth import CurrentUser
from app.boards.access import find
from app.config import AppSettings
from app.db import Session
from app.forms_app.design import FormDesign, shown
from app.forms_app.placing import check_gates, place_design
from app.forms_app.state import ANSWER, answers_total, closed_reason, now
from app.forms_app.templates import TEMPLATES, template_named
from app.inputs import TITLE_LENGTH, Colour, Title
from app.live_changes import BookTeller
from app.models import Book, BookTable, FormCount, TableColumn, TableForm, TableRow
from app.order import end_of
from app.tables.book_copy import fresh_ids, options_of, remap_dict
from app.tables.books import BOOKS_PER_TEAM, books_held
from app.tables.form_rules import DAILY_LIMIT, THANKS
from app.tables.kinds import settle
from app.tables.shape import columns_of
from app.tables.tables import TABLES_PER_BOOK
from app.tables.views_use import grid_view
from app.teams import Role, find_team

router = APIRouter(prefix="/api")

COPY_SUFFIX = " copy"
FORM_BOOK = "Form answers"
FORM_BOOK_COLOUR: Colour = "blue"
# The first column of every form app's table: not asked, and filled with the first text answer
# (or the day), so that the rows can be told apart.
NAME = "Answer"
NO_APP = "That form app does not exist."
EMPTY_DESIGN: dict[str, Any] = {
    "pages": [{"key": "page-1", "title": "", "text": "", "questions": []}]
}


NO_TEMPLATE = "That template does not exist."
ONE_WAY = "Give a template or a design, not both."


class AppIn(BaseModel):
    title: Title
    # One of our templates, by its key; or a design of its own. Nothing when the form starts empty.
    template: str | None = None
    design: FormDesign | None = None

    @model_validator(mode="after")
    def one_way(self) -> "AppIn":
        if self.template is not None and self.design is not None:
            raise ValueError(ONE_WAY)
        return self


class FormTemplate(BaseModel):
    key: str
    title: str
    about: str


def chosen_design(body: AppIn) -> FormDesign:
    """The design a new form app starts with: one of ours, the one given, or an empty one."""
    if body.template is None:
        return body.design or FormDesign.model_validate(EMPTY_DESIGN)
    template = template_named(body.template)
    if template is None:
        raise HTTPException(422, NO_TEMPLATE)
    return FormDesign.model_validate(template["design"])


class FormAppSummary(BaseModel):
    id: UUID
    table_id: UUID
    # The book the form app's table is in, and the caller's role in its team.
    book_id: UUID
    title: str
    # Whether it takes answers now. When it does not, `closed_by` says why.
    open: bool
    closed_by: Literal["hand", "time", "number"] | None
    shared: bool
    answers: int
    last_answer: datetime | None
    role: Role


class FormApp(FormAppSummary):
    design: dict[str, Any]


def summary(
    form: TableForm,
    book_id: UUID,
    role: Role,
    answers: int,
    last: datetime | None,
    taken: int,
) -> FormAppSummary:
    """`taken` is the answers in all, counted by the day, which the limit of answers is set on."""
    reason: Literal["hand", "time", "number"] | None = (
        "hand" if not form.open else closed_reason(form.design, taken, now())
    )
    return FormAppSummary(
        id=form.id,
        table_id=form.table_id,
        book_id=book_id,
        title=form.title,
        open=reason is None,
        closed_by=reason,
        shared=form.token_hash is not None,
        answers=answers,
        last_answer=last,
        role=role,
    )


def is_app(form: TableForm) -> bool:
    return "pages" in form.design


async def app_of(
    session: AsyncSession, app_id: UUID, user_id: UUID, needed: Role, *, lock: bool = False
) -> tuple[TableForm, Book, Role]:
    """A form app the person may reach as `needed`, its book and their role. A plain form answers
    the same 404."""
    form, book, role = await find(session, TableForm, app_id, user_id, needed, lock=lock)
    if not is_app(form):
        raise HTTPException(404, NO_APP)
    return form, book, role


async def design_out(session: AsyncSession, form: TableForm) -> dict[str, Any]:
    """The design to show: each choice question with the choices of its column, with their ids."""
    columns = await columns_of(session, form.table_id)
    choices = {str(column.id): column.options.get("choices", []) for column in columns}
    return shown(form.design, choices)


async def form_book(session: AsyncSession, team_id: UUID) -> Book:
    """The team's book "Form answers", made when it is missing. Call with the team locked."""
    found = await session.scalar(
        select(Book)
        .where(
            Book.team_id == team_id,
            Book.title == FORM_BOOK,
            Book.is_template.is_(False),
            Book.archived_at.is_(None),
        )
        .order_by(Book.created_at, Book.id)
        .limit(1)
    )
    if found is not None:
        return found
    if await books_held(session, team_id, template=False) >= BOOKS_PER_TEAM:
        raise HTTPException(409, f"A team holds {BOOKS_PER_TEAM} books.")
    book = Book(team_id=team_id, title=FORM_BOOK, colour=FORM_BOOK_COLOUR)
    session.add(book)
    await session.flush()
    return book


@router.get("/teams/{team_id}/form-apps")
async def list_apps(team_id: UUID, user: CurrentUser, session: Session) -> list[FormAppSummary]:
    _, role = await find_team(session, team_id, user.id, "viewer")
    counted = (
        select(
            TableRow.table_id,
            func.count().label("answers"),
            func.max(TableRow.created_at).label("last"),
        )
        .select_from(TableRow)
        .join(BookTable, BookTable.id == TableRow.table_id)
        .join(Book, Book.id == BookTable.book_id)
        .where(Book.team_id == team_id)
        .group_by(TableRow.table_id)
        .subquery()
    )
    taken = (
        select(FormCount.form_id, func.sum(FormCount.count).label("taken"))
        .where(FormCount.event == ANSWER)
        .group_by(FormCount.form_id)
        .subquery()
    )
    found = await session.execute(
        select(
            TableForm,
            Book.id,
            func.coalesce(counted.c.answers, 0),
            counted.c.last,
            func.coalesce(taken.c.taken, 0),
        )
        .join(BookTable, BookTable.id == TableForm.table_id)
        .join(Book, Book.id == BookTable.book_id)
        .outerjoin(counted, counted.c.table_id == TableForm.table_id)
        .outerjoin(taken, taken.c.form_id == TableForm.id)
        .where(
            Book.team_id == team_id,
            Book.archived_at.is_(None),
            Book.is_template.is_(False),
            TableForm.design.has_key("pages"),
        )
        .order_by(TableForm.created_at, TableForm.id)
    )
    return [
        summary(form, book_id, role, answers, last, sent)
        for form, book_id, answers, last, sent in found.all()
    ]


@router.get("/teams/{team_id}/form-app-templates")
async def list_templates(team_id: UUID, user: CurrentUser, session: Session) -> list[FormTemplate]:
    await find_team(session, team_id, user.id, "viewer")
    return [
        FormTemplate(key=template["key"], title=template["title"], about=template["about"])
        for template in TEMPLATES
    ]


@router.post("/teams/{team_id}/form-apps", status_code=201)
async def make_app(
    team_id: UUID,
    body: AppIn,
    request: Request,
    user: CurrentUser,
    session: Session,
    settings: AppSettings,
    tell: BookTeller,
) -> FormAppSummary:
    _, role = await find_team(session, team_id, user.id, "member", lock=True)
    design = chosen_design(body)
    check_gates(request, settings, design)
    book = await form_book(session, team_id)
    held = await session.scalar(select(func.count()).where(BookTable.book_id == book.id))
    if (held or 0) >= TABLES_PER_BOOK:
        raise HTTPException(409, f"A book holds {TABLES_PER_BOOK} tables.")
    table = BookTable(
        book_id=book.id,
        title=body.title,
        position=await end_of(session, BookTable, BookTable.book_id == book.id),
    )
    session.add(table)
    await session.flush()
    session.add(
        TableColumn(
            table_id=table.id, title=NAME, kind="text", options=settle("text", {}), position=1
        )
    )
    session.add(grid_view(table.id, 1))
    form = TableForm(
        id=uuid4(),
        table_id=table.id,
        title=body.title,
        about="",
        fields=[],
        thanks=THANKS,
        token_hash=None,
        open=True,
        daily_limit=DAILY_LIMIT,
        design={},
    )
    session.add(form)
    await session.flush()
    saved = await place_design(session, table.id, design, {}, {})
    form.design = saved.design
    form.fields = saved.fields
    await session.commit()
    tell(team_id, book.id)
    return summary(form, book.id, role, 0, None, 0)


@router.get("/form-apps/{app_id}")
async def show_app(app_id: UUID, user: CurrentUser, session: Session) -> FormApp:
    form, book, role = await app_of(session, app_id, user.id, "viewer")
    answers = await session.scalar(select(func.count()).where(TableRow.table_id == form.table_id))
    last = await session.scalar(
        select(func.max(TableRow.created_at)).where(TableRow.table_id == form.table_id)
    )
    taken = await answers_total(session, form.id)
    return FormApp(
        **summary(form, book.id, role, answers or 0, last, taken).model_dump(),
        design=await design_out(session, form),
    )


@router.post("/form-apps/{app_id}/copy", status_code=201)
async def copy_app(
    app_id: UUID, user: CurrentUser, session: Session, tell: BookTeller
) -> FormAppSummary:
    """A copy of a form app: its own table with its columns and its design, in the same book. It has
    no answers and no public link."""
    form, book, role = await app_of(session, app_id, user.id, "member", lock=True)
    held = await session.scalar(select(func.count()).where(BookTable.book_id == book.id))
    if (held or 0) >= TABLES_PER_BOOK:
        raise HTTPException(409, f"A book holds {TABLES_PER_BOOK} tables.")
    table = BookTable(
        book_id=book.id,
        title=f"{form.title}{COPY_SUFFIX}"[:TITLE_LENGTH],
        position=await end_of(session, BookTable, BookTable.book_id == book.id),
    )
    session.add(table)
    await session.flush()
    columns = list(
        await session.scalars(
            select(TableColumn)
            .where(TableColumn.table_id == form.table_id)
            .order_by(TableColumn.position, TableColumn.id)
        )
    )
    ids = fresh_ids(columns)
    session.add_all(
        TableColumn(
            id=UUID(ids[str(column.id)]),
            table_id=table.id,
            title=column.title,
            kind=column.kind,
            options=options_of(column.options, ids),
            position=column.position,
        )
        for column in columns
    )
    session.add(grid_view(table.id, 1))
    copy = TableForm(
        id=uuid4(),
        table_id=table.id,
        title=f"{form.title}{COPY_SUFFIX}"[:TITLE_LENGTH],
        about=form.about,
        fields=[remap_dict(field, ids) for field in form.fields],
        thanks=form.thanks,
        token_hash=None,
        open=form.open,
        daily_limit=form.daily_limit,
        design=remap_dict(form.design, ids),
    )
    session.add(copy)
    await session.commit()
    tell(book.team_id, book.id)
    return summary(copy, book.id, role, 0, None, 0)


class OpenIn(BaseModel):
    open: bool


@router.post("/form-apps/{app_id}/open", status_code=204)
async def set_open(
    app_id: UUID, body: OpenIn, user: CurrentUser, session: Session, tell: BookTeller
) -> None:
    """Closes or opens a form app by hand. A closed form takes no answers, until it is opened."""
    form, book, _ = await app_of(session, app_id, user.id, "member", lock=True)
    form.open = body.open
    await session.commit()
    tell(book.team_id, book.id)
