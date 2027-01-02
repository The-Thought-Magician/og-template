"""Sending one email through the app's own mail sender, for a key that may use its address.

The key must have been made with `--mail PREFIX`, and the From address must start with that prefix.
The server keeps the id and time of each email, not its text, for the 24-hour quota.
"""

from datetime import datetime, timedelta
from email.utils import parseaddr
from uuid import uuid4

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.cloud.auth import Caller
from app.cloud.call import Call, Refused
from app.cloud.mailai import amazon_common
from app.cloud.mailai.tables_amazon import CloudMailSent
from app.platforms import PlatformError
from app.platforms.email import Email

WINDOW = timedelta(hours=24)
SWITCHED_OFF = "Sending email is switched off on this server."
NOT_YOURS = "This key may not send from that address. Make the key with --mail PREFIX."
NOT_AN_ADDRESS = "The sender or the recipient is not an email address."
REJECTED = "The mail sender did not accept the email. Try again later."


def bare_address(value: str, code: str) -> str:
    """The address inside `Name <address>`, refused when it is not one. A line break or a NUL
    anywhere in the value is refused too, because the whole value can become a header."""
    address = parseaddr(value)[1]
    if "@" not in address or any(ch in value for ch in "\r\n\x00"):
        raise Refused(code, NOT_AN_ADDRESS, 400)
    return address


async def sent_in_window(session: AsyncSession, key_id: str, now: datetime) -> int:
    """How many emails the key sent in the last 24 hours."""
    count = await session.scalar(
        select(func.count())
        .select_from(CloudMailSent)
        .where(CloudMailSent.key_id == key_id, CloudMailSent.sent_at > now - WINDOW)
    )
    return int(count or 0)


async def send(call: Call, caller: Caller, email: Email, code: str) -> str:
    """Sends the email and records it. Returns the message id. `code` is the cloud's error name
    for a bad address. A refusal before the send leaves nothing sent and nothing counted."""
    settings = call.settings.mailai
    if not settings.cloud_mail_send or call.mailer is None:
        raise Refused("AccountSendingPausedException", SWITCHED_OFF, 400)
    address = bare_address(email.sender, code)
    bare_address(email.to, code)
    prefix = caller.mail_prefix
    if prefix is None or not address.casefold().startswith(prefix.casefold()):
        raise Refused("AccessDeniedException", NOT_YOURS, 403)
    await amazon_common.lock(call.session, caller.key_id)
    if await sent_in_window(call.session, caller.key_id, call.now) >= settings.cloud_mail_a_day:
        raise Refused(
            "LimitExceededException",
            f"The limit of {settings.cloud_mail_a_day} emails in 24 hours is used up.",
            400,
        )
    try:
        await call.mailer.send(email)
    except PlatformError:
        # Only the platform's name and code are known here; they are not shown.
        raise Refused("MessageRejected", REJECTED, 400) from None
    message_id = str(uuid4())
    call.session.add(CloudMailSent(key_id=caller.key_id, sent_at=call.now, message_id=message_id))
    return message_id
