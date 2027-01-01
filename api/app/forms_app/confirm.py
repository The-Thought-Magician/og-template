"""The link in the email of an answer to a form that takes one answer an email.

Opening it writes the answer, once. The answer is checked against the form as it is now. An email
that has already answered the form gets the same thanks and no second answer.
"""

from datetime import UTC, datetime

from fastapi import APIRouter, HTTPException, Response
from sqlalchemy import select

from app.boards.share import NO_STORE, Opening
from app.config import AppSettings
from app.db import Session
from app.forms_app.answer import checked_answers
from app.forms_app.pending import pending_of
from app.forms_app.state import answers_total, closed_word
from app.live_changes import BookTeller
from app.models import Book, FormAnswerEmail, Team
from app.tables.form_send import (
    Thanks,
    address_hash,
    reach_form,
    refuse_when_full,
    room_for_one,
    write_answer,
)
from app.tables.kinds import Scope
from app.usage import today

router = APIRouter(prefix="/api")

NO_PENDING = "That link is not valid any more. Send the answer again."


@router.post("/forms/confirm", status_code=201)
async def confirm_answer(
    body: Opening,
    response: Response,
    session: Session,
    settings: AppSettings,
    tell: BookTeller,
) -> Thanks:
    response.headers.update(NO_STORE)
    pending = await pending_of(session, body.token)
    if pending is None:
        raise HTTPException(404, NO_PENDING, headers=NO_STORE)
    found = await reach_form(session, pending.form_id)
    if found is None:
        raise HTTPException(404, NO_PENDING, headers=NO_STORE)
    _, book_id, team_id = found
    # The team, then the book, as everywhere; then everything is read again under the locks.
    await session.execute(select(Team.id).where(Team.id == team_id).with_for_update())
    await session.execute(select(Book.id).where(Book.id == book_id).with_for_update())
    pending = await pending_of(session, body.token)
    found = await reach_form(session, pending.form_id) if pending is not None else None
    if pending is None or found is None:
        raise HTTPException(404, NO_PENDING, headers=NO_STORE)
    form, book_id, team_id = found
    thanks = Thanks(thanks=form.thanks)
    answered = await session.get(FormAnswerEmail, (form.id, pending.address_hash))
    if answered is not None:
        await session.delete(pending)
        await session.commit()
        return thanks
    word = closed_word(form.design, await answers_total(session, form.id), datetime.now(UTC))
    if word is not None:
        raise HTTPException(409, word)
    kept, address = await checked_answers(
        session, form.design, form.table_id, pending.cells, Scope(session, team_id)
    )
    day = today()
    bucket = address_hash(settings, day, address)
    await refuse_when_full(session, form, settings, day, bucket, address)
    await room_for_one(session, form.table_id, team_id, settings)
    await write_answer(session, settings, form, kept, day, bucket, team_id)
    session.add(FormAnswerEmail(form_id=form.id, address_hash=pending.address_hash))
    await session.delete(pending)
    await session.commit()
    tell(team_id, book_id)
    return thanks
