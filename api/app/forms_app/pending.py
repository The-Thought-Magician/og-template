"""An answer to a form app that takes one answer an email waits for its address to be confirmed.

The visitor gets a link by email. The answer is kept, as the visitor sent it, for a day, and is
written when the link is opened (see app/forms_app/confirm.py).
"""

import secrets
from datetime import timedelta
from uuid import UUID

from fastapi import HTTPException
from sqlalchemy import delete, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.boards.share import TOKEN_BYTES, digest
from app.config import Settings
from app.forms_app.state import confirms_today, count_up, email_key, now
from app.models import FormPending, TableForm
from app.platforms import PlatformError
from app.platforms.email import Email, Sender
from app.tables.form_rules import FULL

LIFETIME = timedelta(days=1)
# Links waiting for one address: at most this many for each form, and this many over all forms. A
# link waits for a day, so this also caps what one address is sent in a day.
LINKS_PER_FORM = 3
LINKS_PER_ADDRESS = 10
CHECK_MAIL = "Check your email. Open the link in it to send your answer."
EMAIL_NEEDED = "Give an email address, so that the answer can be confirmed."
EMAIL_OFF = "Email is off here, so this form cannot take one answer an email."
NOT_SENT = "The email could not be sent. Try again."


def confirm_email(settings: Settings, form: TableForm, to: str, token: str) -> Email:
    link = f"{settings.web_origin}/form/confirm#token={token}"
    text = (
        f"Open this link to send your answer to {form.title}:\n\n{link}\n\n"
        "The link works once and is valid for a day.\n"
        "If you did not answer, ignore this email.\n"
    )
    return Email(
        sender=settings.email_from,
        to=to,
        subject=f"{settings.app_name}: Confirm your answer",
        text=text,
    )


async def hold(
    session: AsyncSession,
    settings: Settings,
    mailer: Sender | None,
    form: TableForm,
    cells: dict[str, object],
    address: str | None,
) -> str:
    """Keeps the answer until its email confirms it, and sends the link. Returns the message for
    the visitor. Nothing is kept when the email cannot be sent."""
    if mailer is None:
        raise HTTPException(422, EMAIL_OFF)
    if address is None:
        raise HTTPException(422, EMAIL_NEEDED)
    if await confirms_today(session, form.id) >= form.daily_limit:
        raise HTTPException(409, FULL)
    moment = now()
    await session.execute(
        delete(FormPending).where(FormPending.form_id == form.id, FormPending.expires_at <= moment)
    )
    key = email_key(settings, address)
    if (
        await links_waiting(session, key, form.id) >= LINKS_PER_FORM
        or await links_waiting(session, key) >= LINKS_PER_ADDRESS
    ):
        # Over the limit the visitor is told the same, and no mail is sent.
        await session.commit()
        return CHECK_MAIL
    token = secrets.token_urlsafe(TOKEN_BYTES)
    session.add(
        FormPending(
            token_hash=digest(token),
            form_id=form.id,
            address_hash=key,
            cells=cells,
            expires_at=moment + LIFETIME,
        )
    )
    await count_up(session, form.id, "confirm")
    await session.commit()
    try:
        await mailer.send(confirm_email(settings, form, address, token))
    except PlatformError:
        await session.execute(delete(FormPending).where(FormPending.token_hash == digest(token)))
        await session.commit()
        raise HTTPException(502, NOT_SENT) from None
    return CHECK_MAIL


async def links_waiting(session: AsyncSession, key: str, form_id: UUID | None = None) -> int:
    """How many links wait for an address, for one form or for all of them: sent, not opened and
    not out of date."""
    query = select(func.count()).where(
        FormPending.address_hash == key, FormPending.expires_at > now()
    )
    if form_id is not None:
        query = query.where(FormPending.form_id == form_id)
    return int(await session.scalar(query) or 0)


async def pending_of(session: AsyncSession, token: str) -> FormPending | None:
    """The answer waiting behind this link, while it is still valid."""
    return await session.scalar(
        select(FormPending).where(
            FormPending.token_hash == digest(token), FormPending.expires_at > now()
        )
    )
