"""A form, read and answered by anyone with its link, without an account.

The form shows its title, its about text and its fields: the label, the help, the required mark,
the kind and the choices. Nothing else of the table is shown. An answer goes through the same checks
as a member's cell, and adds one row with no person on it.

Its limits are the form's daily limit, the answers one email may send to it in a day, and the row
limits of the table and of the team. Each of them answers the same sentence, with no word on why.
A filled `trap` answers as if the answer worked, and keeps nothing.
"""

import hashlib
import hmac
from datetime import UTC, date, datetime, timedelta
from typing import Any
from uuid import UUID, uuid4

from fastapi import APIRouter, HTTPException, Request, Response
from pydantic import BaseModel, Field
from sqlalchemy import Row, Select, delete, func, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.sql.elements import ColumnElement

from app.automations import hooks
from app.boards.share import NO_STORE, Opening, Token, digest
from app.config import AppSettings, Settings
from app.db import Session
from app.forms_app.answer import attach_files, checked_answers, quiz_result, with_answer_cell
from app.forms_app.apps import design_out, is_app
from app.forms_app.design import for_visitors, frame_ancestors
from app.forms_app.pending import hold
from app.forms_app.state import ANSWER, answers_total, closed_word, count_up
from app.inputs import TEXT_LENGTH
from app.live_changes import BookTeller
from app.models import Book, BookTable, FormSend, TableColumn, TableForm, TableRow, Team
from app.tables.form_rules import FIELDS_PER_FORM, FULL
from app.tables.kinds import Scope, check
from app.tables.rows import check_room, place_new
from app.tables.shape import columns_of
from app.usage import today

router = APIRouter(prefix="/api")

NO_FORM = "That form does not exist."
UNKNOWN_FIELD = "Pick a field of this form."


class PublicChoice(BaseModel):
    id: UUID
    name: str


class PublicField(BaseModel):
    # The column the answer is written to: the key of the cell.
    id: UUID
    kind: str
    label: str
    help: str
    required: bool
    choices: list[PublicChoice]


class PublicForm(BaseModel):
    title: str
    about: str
    fields: list[PublicField]
    # A form app's pages, questions and settings as a visitor sees them. None for a plain form.
    design: dict[str, Any] | None = None
    # What a visitor reads when a form app takes no answers now. None while it takes them.
    closed: str | None = None
    # The policy for a page that frames the form, from the sites the maker listed. Form apps only.
    frame_ancestors: str | None = None


class Answer(BaseModel):
    token: Token
    cells: dict[str, object] = Field(default_factory=dict, max_length=FIELDS_PER_FORM)
    trap: str = Field(default="", max_length=TEXT_LENGTH)


class Thanks(BaseModel):
    thanks: str
    # A quiz's score and how many questions had a right answer; the right answers when shown.
    score: int | None = None
    out_of: int | None = None
    right: dict[str, str] | None = None


def open_forms(*where: ColumnElement[bool]) -> Select[TableForm, UUID, UUID]:
    """The open forms that match, with their book's id and their team's id."""
    return (
        select(TableForm, Book.id, Book.team_id)
        .join(BookTable, BookTable.id == TableForm.table_id)
        .join(Book, Book.id == BookTable.book_id)
        .where(TableForm.open.is_(True), Book.archived_at.is_(None), *where)
        .execution_options(populate_existing=True)
    )


async def reach(session: AsyncSession, token: str) -> Row[TableForm, UUID, UUID] | None:
    """The open form of this link, with its book's id and its team's id. Nothing is found for an
    unknown link, a closed form, a removed one or a form in an archived book: the same answer."""
    return (await session.execute(open_forms(TableForm.token_hash == digest(token)))).first()


async def reach_form(session: AsyncSession, form_id: UUID) -> Row[TableForm, UUID, UUID] | None:
    """The same as `reach`, for the form itself: used when a confirmed answer is written."""
    return (await session.execute(open_forms(TableForm.id == form_id))).first()


def public_field(column: TableColumn, field: dict[str, Any]) -> PublicField:
    """A field as the public sees it. Only a choice column has choices, and only their names."""
    choices = [
        PublicChoice(id=choice["id"], name=choice["name"])
        for choice in column.options.get("choices", [])
    ]
    return PublicField(
        id=column.id,
        kind=column.kind,
        label=field["label"],
        help=field["help"],
        required=field["required"],
        choices=choices,
    )


def address_hash(settings: Settings, day: date, address: str | None) -> str:
    """A keyed hash of the address with the day in it, so that one address cannot be followed from
    one day to the next, and the address cannot be read back. An answer with no address shares one
    hash of its own for the day, which counts toward the form's daily limit only."""
    text = f"{day.isoformat()}|{(address or '').lower()}"
    key = settings.form_key.get_secret_value().encode()
    return hmac.new(key, text.encode(), hashlib.sha256).hexdigest()


async def checked_answer(
    session: AsyncSession, form: TableForm, cells: dict[str, object], scope: Scope
) -> tuple[dict[str, object], str | None]:
    """What each field stores, and the first email given, which is the address of the answer."""
    asked = {field["column"]: field for field in form.fields}
    if any(key not in asked for key in cells):
        raise HTTPException(422, UNKNOWN_FIELD)
    columns = {str(column.id): column for column in await columns_of(session, form.table_id)}
    kept: dict[str, object] = {}
    address: str | None = None
    for key, field in asked.items():
        column = columns[key]
        try:
            stored = await check(scope, column, cells.get(key))
        except ValueError as error:
            raise HTTPException(422, f"{field['label']}: {error}") from None
        if stored is None:
            if field["required"]:
                raise HTTPException(422, f"{field['label']} is required.")
            continue
        kept[key] = stored
        if column.kind == "email" and address is None:
            address = str(stored)
    return kept, address


async def refuse_when_full(
    session: AsyncSession,
    form: TableForm,
    settings: Settings,
    day: date,
    bucket: str,
    address: str | None,
) -> None:
    """Refuses when this email has sent its answers today, or the form has had its answers today."""
    if address is not None:
        sent = await session.scalar(
            select(FormSend.count).where(
                FormSend.form_id == form.id,
                FormSend.day == day,
                FormSend.address_hash == bucket,
            )
        )
        if (sent or 0) >= settings.form_answers_a_day:
            raise HTTPException(429, FULL)
    taken = await session.scalar(
        select(func.coalesce(func.sum(FormSend.count), 0)).where(
            FormSend.form_id == form.id, FormSend.day == day
        )
    )
    if (taken or 0) >= form.daily_limit:
        raise HTTPException(409, FULL)


async def room_for_one(
    session: AsyncSession, table_id: UUID, team_id: UUID, settings: Settings
) -> None:
    """Refuses with the one sentence when the table or the free team has no row left. The member's
    sentence names the limit; this one must not say why."""
    try:
        await check_room(session, table_id, team_id, 1, settings)
    except HTTPException:
        raise HTTPException(409, FULL) from None


@router.post("/forms/show", response_model_exclude_none=True)
async def show_form(body: Opening, response: Response, session: Session) -> PublicForm:
    response.headers.update(NO_STORE)
    found = await reach(session, body.token)
    if found is None:
        raise HTTPException(404, NO_FORM, headers=NO_STORE)
    form, _, _ = found
    columns = {str(column.id): column for column in await columns_of(session, form.table_id)}
    design = None
    closed = None
    frame = None
    if is_app(form):
        design = for_visitors(await design_out(session, form))
        total = await answers_total(session, form.id)
        closed = closed_word(form.design, total, datetime.now(UTC))
        frame = frame_ancestors(form.design["embed_sites"])
    return PublicForm(
        title=form.title,
        about=form.about,
        fields=[public_field(columns[field["column"]], field) for field in form.fields],
        design=design,
        closed=closed,
        frame_ancestors=frame,
    )


async def write_answer(
    session: AsyncSession,
    settings: Settings,
    form: TableForm,
    kept: dict[str, object],
    day: date,
    bucket: str,
    team_id: UUID,
) -> None:
    """Adds the answer as a row, and counts it toward the form's limits. Call with the team and
    the book locked. The caller commits."""
    if is_app(form):
        kept = await with_answer_cell(session, form.table_id, form.design, kept, day)
    now = datetime.now(UTC)
    row = TableRow(
        id=uuid4(),
        table_id=form.table_id,
        cells=kept,
        position=0,
        created_at=now,
        updated_at=now,
        # The answer has no person on it: nobody is signed in.
        created_by=None,
    )
    await place_new(session, form.table_id, [row], None)
    if is_app(form):
        await attach_files(session, form.table_id, row, kept)
    await hooks.form_answered(session, settings, team_id, form.table_id, form.id, row.id)
    await session.execute(
        insert(FormSend)
        .values(form_id=form.id, day=day, address_hash=bucket, count=1)
        .on_conflict_do_update(
            index_elements=[FormSend.form_id, FormSend.day, FormSend.address_hash],
            set_={"count": FormSend.count + 1},
        )
    )
    # Today and yesterday are kept; older days go on each answer.
    await session.execute(
        delete(FormSend).where(
            FormSend.form_id == form.id,
            FormSend.day < day - timedelta(days=1),
        )
    )
    if is_app(form):
        await count_up(session, form.id, ANSWER)


@router.post("/forms/send", status_code=201, response_model_exclude_none=True)
async def send_answer(
    body: Answer,
    request: Request,
    response: Response,
    session: Session,
    settings: AppSettings,
    tell: BookTeller,
) -> Thanks:
    response.headers.update(NO_STORE)
    found = await reach(session, body.token)
    if found is None:
        raise HTTPException(404, NO_FORM, headers=NO_STORE)
    form, book_id, team_id = found
    if body.trap:
        return Thanks(thanks=form.thanks)
    # The team, then the book, as everywhere: the rows of the team are counted under this lock.
    await session.execute(select(Team.id).where(Team.id == team_id).with_for_update())
    await session.execute(select(Book.id).where(Book.id == book_id).with_for_update())
    # Read again under the lock: the form may have been closed or removed while this waited.
    found = await reach(session, body.token)
    if found is None:
        raise HTTPException(404, NO_FORM, headers=NO_STORE)
    form, book_id, team_id = found
    if is_app(form):
        word = closed_word(form.design, await answers_total(session, form.id), datetime.now(UTC))
        if word is not None:
            raise HTTPException(409, word)
        kept, address = await checked_answers(
            session, form.design, form.table_id, body.cells, Scope(session, team_id)
        )
    else:
        kept, address = await checked_answer(session, form, body.cells, Scope(session, team_id))
    day = today()
    bucket = address_hash(settings, day, address)
    await refuse_when_full(session, form, settings, day, bucket, address)
    await room_for_one(session, form.table_id, team_id, settings)
    if is_app(form) and form.design["one_answer_an_email"]:
        message = await hold(session, settings, request.app.state.email, form, kept, address)
        return Thanks(thanks=message)
    await write_answer(session, settings, form, kept, day, bucket, team_id)
    await session.commit()
    tell(team_id, book_id)
    quiz = (
        await quiz_result(session, form.design, form.table_id, body.cells) if is_app(form) else None
    )
    if quiz is None:
        return Thanks(thanks=form.thanks)
    score, out_of, right = quiz
    return Thanks(thanks=form.thanks, score=score, out_of=out_of, right=right)
