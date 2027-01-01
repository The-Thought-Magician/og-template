"""How far visitors get: a form app counts its starts, its finishes and the questions people left
at, a day at a time. Nothing identifies a visitor, so a count is all that is kept."""

from typing import Literal

from fastapi import APIRouter, HTTPException, Response
from pydantic import BaseModel, model_validator

from app.boards.share import NO_STORE, Token
from app.db import Session
from app.forms_app.design import Key, questions_of
from app.forms_app.state import count_up
from app.tables.form_send import NO_FORM, reach

router = APIRouter(prefix="/api")

QUESTION_FOR_LEAVING = "Say which question a visitor left at, and only then."
UNKNOWN_QUESTION = "Pick a question of this form."


class Progress(BaseModel):
    token: Token
    event: Literal["start", "finish", "left"]
    question: Key | None = None

    @model_validator(mode="after")
    def question_only_when_leaving(self) -> "Progress":
        if (self.event == "left") != (self.question is not None):
            raise ValueError(QUESTION_FOR_LEAVING)
        return self


@router.post("/forms/progress", status_code=204)
async def count_progress(body: Progress, response: Response, session: Session) -> None:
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
    await count_up(session, form.id, body.event, body.question or "")
    await session.commit()
