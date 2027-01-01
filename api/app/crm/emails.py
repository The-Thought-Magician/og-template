"""Emails logged on a CRM's timeline. A person pastes an email, or uploads an .eml file, and it goes
on the timeline of each person whose address is in its From, To or Cc. Nothing is read from a
mailbox here, and no attachment is kept."""

import email
from dataclasses import dataclass
from datetime import UTC, datetime
from email import policy
from email.message import Message
from email.utils import getaddresses, parsedate_to_datetime
from uuid import UUID

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, Field
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth import CurrentUser
from app.boards.access import find
from app.crm.scope import NO_NAME, crm_row, names_of, table_of
from app.crm.timeline import Named
from app.db import Session
from app.html_text import html_text
from app.imports import body_of
from app.live_changes import BookTeller
from app.models import CrmBook, CrmEntry, TableRow

router = APIRouter(prefix="/api")

MAX_BYTES = 5 * 1024 * 1024
TEXT_LIMIT = 20_000
TOO_BIG = "An email is at most 5 MB."
UNREADABLE = "That email cannot be read."
NOT_A_PERSON = "No person in this CRM has an address in this email."
NO_TEXT = "Email with no text"


class Pasted(BaseModel):
    text: str = Field(min_length=1)
    # The people the text goes to, for a text with no headers. Without them, its addresses decide.
    rows: list[UUID] | None = Field(default=None, min_length=1, max_length=100)


class Logged(BaseModel):
    people: list[Named]


@dataclass(frozen=True)
class Mail:
    addresses: set[str]
    text: str
    sent: datetime | None


def sent_at(message: Message) -> datetime | None:
    """The date of the Date header in UTC, or None when it is missing or cannot be read."""
    if "Date" not in message:
        return None
    try:
        sent = parsedate_to_datetime(str(message["Date"]))
    except (TypeError, ValueError, IndexError):
        return None
    if sent.tzinfo is None:
        sent = sent.replace(tzinfo=UTC)
    return sent.astimezone(UTC)


def parsed(raw: bytes) -> Mail:
    """The addresses of the headers and the text: the subject, then the plain text or else the
    HTML read as text. Only the body parts are read, so attachments are never kept."""
    try:
        message = email.message_from_bytes(raw, policy=policy.default)
        # Empty headers are left out: an empty address would hide the ones after it.
        headers = [str(message[name]) for name in ("From", "To", "Cc") if name in message]
        addresses = {address.casefold() for _, address in getaddresses(headers) if address}
        body = message.get_body(preferencelist=("plain", "html"))
        content = "" if body is None else str(body.get_content())
        if body is not None and body.get_content_type() == "text/html":
            content = html_text(content)
    except (LookupError, ValueError, KeyError, TypeError):
        raise HTTPException(422, UNREADABLE) from None
    text = f"{message.get('Subject', '')}\n\n{content}".strip()
    return Mail(addresses=addresses, text=text[:TEXT_LIMIT] or NO_TEXT, sent=sent_at(message))


async def log(
    session: AsyncSession,
    crm: CrmBook,
    user_id: UUID,
    raw: bytes,
    rows: list[UUID] | None = None,
) -> list[TableRow]:
    """Puts the email on the timeline of each person it is from or to, or of the people given.
    Returns those people. The entry is dated by the email's own Date, and by now when that is
    missing or in the future."""
    mail = parsed(raw)
    people: list[TableRow] = []
    if rows is not None:
        for row_id in dict.fromkeys(rows):
            person = await crm_row(session, crm, row_id)
            if person.table_id != table_of(crm, "people"):
                raise HTTPException(422, NOT_A_PERSON)
            people.append(person)
    elif mail.addresses:
        found = select(TableRow).where(
            TableRow.table_id == table_of(crm, "people"),
            func.lower(TableRow.cells[crm.roles["people.email"]].astext).in_(list(mail.addresses)),
        )
        people = list(await session.scalars(found))
    if not people:
        raise HTTPException(422, NOT_A_PERSON)
    now = datetime.now(UTC)
    at = mail.sent if mail.sent is not None and mail.sent <= now else now
    for person in people:
        session.add(
            CrmEntry(
                crm_id=crm.id,
                row_id=person.id,
                kind="email",
                text=mail.text,
                user_id=user_id,
                at=at,
            )
        )
    return people


async def answer(session: AsyncSession, people: list[TableRow]) -> Logged:
    names = await names_of(session, people)
    return Logged(people=[Named(id=row.id, name=names.get(row.id, NO_NAME)) for row in people])


@router.post("/crm/{crm_id}/emails", status_code=201)
async def paste_email(
    crm_id: UUID, body: Pasted, user: CurrentUser, session: Session, tell: BookTeller
) -> Logged:
    crm, book, _ = await find(session, CrmBook, crm_id, user.id, "member")
    raw = body.text.encode("utf-8", "replace")
    if len(raw) > MAX_BYTES:
        raise HTTPException(413, TOO_BIG)
    people = await log(session, crm, user.id, raw, body.rows)
    shown = await answer(session, people)
    await session.commit()
    tell(book.team_id, book.id)
    return shown


@router.post("/crm/{crm_id}/emails/eml", status_code=201)
async def upload_email(
    crm_id: UUID, request: Request, user: CurrentUser, session: Session, tell: BookTeller
) -> Logged:
    crm, book, _ = await find(session, CrmBook, crm_id, user.id, "member")
    raw = await body_of(request, MAX_BYTES, TOO_BIG)
    people = await log(session, crm, user.id, raw)
    shown = await answer(session, people)
    await session.commit()
    tell(book.team_id, book.id)
    return shown
