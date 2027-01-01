"""The public link of a form: an owner makes it, makes another in its place, or stops it.

Anyone with the link reads and answers the form (see form_send). The token follows the rules of the
board link (see boards/share.py), and only its hash is kept.
"""

import secrets
from uuid import UUID

from fastapi import APIRouter
from pydantic import BaseModel

from app.auth import CurrentUser
from app.boards.access import find
from app.boards.share import TOKEN_BYTES, digest
from app.config import AppSettings
from app.db import Session
from app.live_changes import BookTeller
from app.models import TableForm

router = APIRouter(prefix="/api")


class FormLink(BaseModel):
    link: str
    # The address a page frames the form at: a form app only.
    embed: str | None = None


@router.post("/forms/{form_id}/share", status_code=201)
async def make_link(
    form_id: UUID, user: CurrentUser, session: Session, settings: AppSettings, tell: BookTeller
) -> FormLink:
    form, book, _ = await find(session, TableForm, form_id, user.id, "owner", lock=True)
    token = secrets.token_urlsafe(TOKEN_BYTES)
    form.token_hash = digest(token)
    await session.commit()
    tell(book.team_id, book.id)
    embed = f"{settings.web_origin}/form/embed/{form.id}" if "pages" in form.design else None
    return FormLink(link=f"{settings.web_origin}/form#token={token}", embed=embed)


@router.delete("/forms/{form_id}/share", status_code=204)
async def stop_link(form_id: UUID, user: CurrentUser, session: Session, tell: BookTeller) -> None:
    form, book, _ = await find(session, TableForm, form_id, user.id, "owner", lock=True)
    form.token_hash = None
    await session.commit()
    tell(book.team_id, book.id)
