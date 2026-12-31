"""Email steps: a plain text email from the app, with a link that stops this automation's mail.

An address that asked to stop gets nothing more from that automation. The stop link carries a
token; only its hash is kept, next to the address's keyed hash, so neither is readable at rest.
"""

import hashlib
import hmac
import secrets

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.accounts import deliver
from app.auth import digest
from app.automations.hooks import email_limit, take_day
from app.automations.shapes import Email
from app.automations.values import Ctx, StepFailed, Texts, fill, texts_of
from app.jobs import Services
from app.models import AutomationStop, Team, User
from app.platforms import connect
from app.platforms.email import Email as Mail
from app.platforms.email import Sender
from app.teams import NO_PERSON, role_of

EMAIL_OFF = "Email is off here."
NOT_SET_UP = "Email is not set up here."
STOPPED = "That address asked not to get these emails."
USED_UP = "The team's emails for today are used up."
NO_ADDRESS = "The column holds no email address."
NOT_SENT = "The email platform did not take the email."


def address_key(services: Services, address: str) -> str:
    key = services.settings.form_key.get_secret_value().encode()
    return hmac.new(key, address.strip().casefold().encode(), hashlib.sha256).hexdigest()


def sender_for(services: Services) -> Sender:
    name = services.settings.email_provider or (
        None if services.settings.web_origin.startswith("https://") else "outbox"
    )
    if name is None:
        raise StepFailed(NOT_SET_UP)
    return connect("email", name, services.http, Sender)


async def address_for(session: AsyncSession, ctx: Ctx, step: Email, texts: Texts) -> str:
    if step.user_id is not None:
        if await role_of(session, ctx.team_id, step.user_id) is None:
            raise StepFailed(NO_PERSON)
        return await session.scalar(select(User.email).where(User.id == step.user_id)) or ""
    address = texts.by_id.get(str(step.column), "")
    if "@" not in address:
        raise StepFailed(NO_ADDRESS)
    return address


async def stop_link(session: AsyncSession, services: Services, ctx: Ctx, address: str) -> str:
    """A new token for this address, which replaces the last one, and the link that uses it."""
    token = secrets.token_urlsafe(32)
    await session.execute(
        insert(AutomationStop)
        .values(
            automation_id=ctx.automation_id,
            address_hash=address_key(services, address),
            token_hash=digest(token),
        )
        .on_conflict_do_update(
            index_elements=[AutomationStop.automation_id, AutomationStop.address_hash],
            set_={"token_hash": digest(token)},
        )
    )
    return f"{services.settings.web_origin}/stop#token={token}"


async def send_email(services: Services, ctx: Ctx, step: Email) -> str:
    """Sends the email, or says why it did not go. A stopped address, a used-up day and email
    switched off are sentences, not failures."""
    if not services.settings.automation_email:
        return EMAIL_OFF
    sender = sender_for(services)
    async with services.sessions.begin() as session:
        texts = await texts_of(session, ctx)
        address = await address_for(session, ctx, step, texts)
        stop = await session.scalar(
            select(AutomationStop).where(
                AutomationStop.automation_id == ctx.automation_id,
                AutomationStop.address_hash == address_key(services, address),
            )
        )
        if stop is not None and stop.stopped_at is not None:
            return STOPPED
        limit = await email_limit(session, services.settings, ctx.team_id)
        if not await take_day(session, ctx.team_id, "emails", limit):
            return USED_UP
        team = await session.get(Team, ctx.team_id)
        assert team is not None
        link = await stop_link(session, services, ctx, address)
        message = Mail(
            sender=services.settings.email_from,
            to=address,
            subject=f"{team.name}: {fill(step.subject, texts)}",
            text=(
                f"{fill(step.text, texts)}\n\n"
                f'This email comes from the automation "{ctx.title}" of the team "{team.name}".\n'
                f"To stop these emails, open this link: {link}\n"
            ),
        )
    if not await deliver(sender, message):
        raise StepFailed(NOT_SENT)
    return "Sent an email."
