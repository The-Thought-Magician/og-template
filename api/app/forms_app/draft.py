"""Describe a form: a sentence becomes a draft design. The person looks at the draft, and only then
makes the form with it. The draft names no column and no choice id: those are made when it is saved.
"""

from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Request
from pydantic import BaseModel, StringConstraints

from app.ai import ai_for, as_content
from app.auth import CurrentUser
from app.config import AppSettings
from app.db import Session
from app.forms_app.design import FormDesign, unbound
from app.forms_app.placing import check_gates
from app.inputs import Title
from app.teams import find_team

router = APIRouter(prefix="/api")

DESCRIBE_LENGTH = 2000
PROMPT = """Make a form from the request below. Answer with a title and a design.

A design has pages, each with a key and questions. A question has a key (lower case words and
hyphens, unique in the form), a kind, a label, and required true or false. Kinds: text, long_text,
url, email, phone, number, checkbox, date, choice, choices, rating, yes_no, scale (0 to 10),
ranking, matrix (rows and choices), section (text only). A choice, choices, ranking or matrix
question has choices, each with a name and a colour. A yes/no question has no choices.

A show rule {question, op, value} shows a question only when an earlier question fits it. A logic
rule {op, value, goto} goes to a later page or to "end". Keep the form short and plain.
Give no ids: columns and choices are made when the form is saved."""


class DescribeIn(BaseModel):
    text: Annotated[
        str, StringConstraints(strip_whitespace=True, min_length=1, max_length=DESCRIBE_LENGTH)
    ]


class Draft(BaseModel):
    title: Title
    design: FormDesign


class FormDraft(BaseModel):
    title: str
    design: FormDesign


@router.post("/teams/{team_id}/form-apps/describe", status_code=201)
async def describe_app(
    team_id: UUID,
    body: DescribeIn,
    request: Request,
    user: CurrentUser,
    session: Session,
    settings: AppSettings,
) -> FormDraft:
    """A draft from a sentence. It is not saved: the person makes the form from it later."""
    await find_team(session, team_id, user.id, "member")
    ai = await ai_for(request, session, user, team_id)
    draft = await ai.ask_json(Draft, f"{PROMPT}\n\n{as_content('request', body.text)}")
    design = unbound(draft.design)
    check_gates(request, settings, design)
    return FormDraft(title=draft.title, design=design)
