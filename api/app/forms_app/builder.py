"""Saves the design of a form app. A removed question's columns are asked about first, as the
answers in them would be lost from the form."""

from uuid import UUID

from fastapi import APIRouter, HTTPException, Request

from app.auth import CurrentUser
from app.config import AppSettings
from app.db import Session
from app.forms_app.apps import app_of
from app.forms_app.design import FormDesign, Strict
from app.forms_app.placing import answers_in, check_gates, place_design, questions_by_key
from app.live_changes import BookTeller
from app.tables.columns import drop_column
from app.tables.shape import columns_of

router = APIRouter(prefix="/api")

NEEDS_CONFIRM = (
    'The question "{label}" has {count} answers. Send "confirm": true to remove it. '
    'Its columns and answers stay unless "delete_columns" is true.'
)


class DesignChange(Strict):
    design: FormDesign
    confirm: bool = False
    delete_columns: bool = False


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
    check_gates(request, settings, body.design)
    columns = {column.id: column for column in await columns_of(session, form.table_id)}
    stored = questions_by_key(form.design)
    saved = await place_design(session, form.table_id, body.design, stored, columns)
    if not body.confirm:
        for column_id in saved.gone:
            count = await answers_in(session, form.table_id, column_id)
            if count:
                label = columns[column_id].title
                raise HTTPException(409, NEEDS_CONFIRM.format(label=label, count=count))
    form.design = saved.design
    form.fields = saved.fields
    await session.flush()
    if body.delete_columns:
        for column_id in saved.gone:
            await drop_column(session, book.team_id, columns[column_id])
    await session.commit()
    tell(book.team_id, book.id)
