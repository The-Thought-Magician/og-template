"""Forms of a table: members make, change, copy and delete them, and an owner sets the daily limit.

A form adds rows to its table. The public link is made by an owner (see form_share), and anyone
with it reads and answers the form (see form_send).
"""

from uuid import UUID, uuid4

from fastapi import APIRouter, HTTPException
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth import CurrentUser
from app.boards.access import find
from app.db import Session
from app.forms_app.apps import is_app
from app.inputs import TITLE_LENGTH
from app.live_changes import BookTeller
from app.models import BookTable, TableForm
from app.tables.form_rules import (
    DAILY_LIMIT,
    FORMS_LIMIT,
    FORMS_PER_TABLE,
    FormChange,
    FormIn,
    FormLimit,
    FormOut,
    checked_fields,
    form_out,
)

router = APIRouter(prefix="/api")

COPY_SUFFIX = " copy"
APP_FORM = "A form app is changed with its own routes."


async def count_forms(session: AsyncSession, table_id: UUID) -> int:
    held = await session.scalar(
        select(func.count()).select_from(TableForm).where(TableForm.table_id == table_id)
    )
    return held or 0


@router.get("/tables/{table_id}/forms")
async def list_forms(table_id: UUID, user: CurrentUser, session: Session) -> list[FormOut]:
    await find(session, BookTable, table_id, user.id, "viewer")
    forms = await session.scalars(
        select(TableForm)
        .where(TableForm.table_id == table_id)
        .order_by(TableForm.created_at, TableForm.id)
    )
    return [form_out(form) for form in forms]


@router.post("/tables/{table_id}/forms", status_code=201)
async def make_form(
    table_id: UUID, body: FormIn, user: CurrentUser, session: Session, tell: BookTeller
) -> FormOut:
    _, book, _ = await find(session, BookTable, table_id, user.id, "member", lock=True)
    if await count_forms(session, table_id) >= FORMS_PER_TABLE:
        raise HTTPException(409, FORMS_LIMIT)
    form = TableForm(
        id=uuid4(),
        table_id=table_id,
        title=body.title,
        about=body.about,
        fields=await checked_fields(session, table_id, body.fields),
        thanks=body.thanks,
        token_hash=None,
        open=body.open,
        daily_limit=DAILY_LIMIT,
    )
    session.add(form)
    await session.commit()
    tell(book.team_id, book.id)
    return form_out(form)


@router.post("/forms/{form_id}", status_code=204)
async def change_form(
    form_id: UUID, body: FormChange, user: CurrentUser, session: Session, tell: BookTeller
) -> None:
    form, book, _ = await find(session, TableForm, form_id, user.id, "member", lock=True)
    if is_app(form):
        raise HTTPException(409, APP_FORM)
    if body.title is not None:
        form.title = body.title
    if body.about is not None:
        form.about = body.about
    if body.thanks is not None:
        form.thanks = body.thanks
    if body.open is not None:
        form.open = body.open
    if body.fields is not None:
        form.fields = await checked_fields(session, form.table_id, body.fields)
    await session.commit()
    tell(book.team_id, book.id)


@router.post("/forms/{form_id}/copy", status_code=201)
async def copy_form(
    form_id: UUID, user: CurrentUser, session: Session, tell: BookTeller
) -> FormOut:
    form, book, _ = await find(session, TableForm, form_id, user.id, "member", lock=True)
    if is_app(form):
        raise HTTPException(409, APP_FORM)
    if await count_forms(session, form.table_id) >= FORMS_PER_TABLE:
        raise HTTPException(409, FORMS_LIMIT)
    copy = TableForm(
        id=uuid4(),
        table_id=form.table_id,
        title=f"{form.title}{COPY_SUFFIX}"[:TITLE_LENGTH],
        about=form.about,
        fields=[dict(field) for field in form.fields],
        thanks=form.thanks,
        # A copy has no public link until its owner makes one.
        token_hash=None,
        open=form.open,
        daily_limit=form.daily_limit,
    )
    session.add(copy)
    await session.commit()
    tell(book.team_id, book.id)
    return form_out(copy)


@router.post("/forms/{form_id}/limit", status_code=204)
async def set_limit(
    form_id: UUID, body: FormLimit, user: CurrentUser, session: Session, tell: BookTeller
) -> None:
    form, book, _ = await find(session, TableForm, form_id, user.id, "owner", lock=True)
    form.daily_limit = body.daily_limit
    await session.commit()
    tell(book.team_id, book.id)


@router.delete("/forms/{form_id}", status_code=204)
async def remove_form(form_id: UUID, user: CurrentUser, session: Session, tell: BookTeller) -> None:
    form, book, _ = await find(session, TableForm, form_id, user.id, "member", lock=True)
    await session.delete(form)
    await session.commit()
    tell(book.team_id, book.id)
