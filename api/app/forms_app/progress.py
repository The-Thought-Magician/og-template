"""How far visitors get: a form app counts its starts, its finishes and the questions people left
at, a day at a time. Nothing identifies a visitor, so a count is all that is kept."""

import hashlib
import hmac
from typing import Literal

from fastapi import APIRouter, HTTPException, Request, Response
from pydantic import BaseModel, model_validator

from app.boards.share import NO_STORE, Token
from app.config import AppSettings
from app.db import Session
from app.forms_app.design import Key, questions_of
from app.forms_app.state import count_up
from app.rate import Window
from app.tables.form_send import NO_FORM, reach

router = APIRouter(prefix="/api")

QUESTION_FOR_LEAVING = "Say which question a visitor left at, and only then."
UNKNOWN_QUESTION = "Pick a question of this form."
MINUTE = 60.0
# The most of each event that one address may count in a minute. The rest are dropped, unanswered.
PER_MINUTE = {"start": 1, "finish": 1, "left": 50}


class Progress(BaseModel):
    token: Token
    event: Literal["start", "finish", "left"]
    question: Key | None = None

    @model_validator(mode="after")
    def question_only_when_leaving(self) -> "Progress":
        if (self.event == "left") != (self.question is not None):
            raise ValueError(QUESTION_FOR_LEAVING)
        return self


def windows() -> dict[str, Window]:
    """One window for each event, in this process: the counts an address may make in a minute."""
    return {event: Window(limit, MINUTE) for event, limit in PER_MINUTE.items()}


def address_key(settings: AppSettings, address: str) -> str:
    """A keyed hash of the address of a visitor, so that no address is kept, not even in memory."""
    key = settings.form_key.get_secret_value().encode()
    return hmac.new(key, f"progress|{address}".encode(), hashlib.sha256).hexdigest()


@router.post("/forms/progress", status_code=204)
async def count_progress(
    body: Progress,
    request: Request,
    response: Response,
    session: Session,
    settings: AppSettings,
) -> None:
    response.headers.update(NO_STORE)
    found = await reach(session, body.token)
    if found is None:
        raise HTTPException(404, NO_FORM, headers=NO_STORE)
    form, _, _ = found
    if "pages" not in form.design:
        raise HTTPException(404, NO_FORM, headers=NO_STORE)
    keys = {question["key"] for question in questions_of(form.design)}
    if body.question is not None and body.question not in keys:
        raise HTTPException(422, UNKNOWN_QUESTION)
    address = request.client.host if request.client else ""
    if not request.app.state.progress_limit[body.event].take(address_key(settings, address)):
        return
    await count_up(session, form.id, body.event, body.question or "")
    await session.commit()
