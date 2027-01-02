"""Codes of Amazon Cognito on this machine: the six digits sent for sign-up, for a forgotten
password, and for a changed email.

A code is kept only as an HMAC with a key from CLOUD_SECRET. It lasts
`identity_amazon_code_minutes`, and five wrong tries use it up. A code is sent only through the
app's mail sender, and only when IDENTITY_AMAZON_EMAIL is on. Otherwise the call is refused, so
no one waits for mail that never comes.
"""

import hashlib
import hmac
import secrets
from collections.abc import Awaitable, Callable
from datetime import timedelta

from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.cloud.call import Call, Refused
from app.cloud.identity.amazon_common import digest_key, keep_failure
from app.cloud.identity.settings_amazon import amazon_settings
from app.cloud.identity.tables_amazon import CognitoCode, CognitoPool
from app.platforms.email import Email, Sender

# Wrong tries a code takes before it is used up.
MAX_TRIES = 5
# Codes one user may be sent for one purpose in an hour.
MAX_SENDS_PER_HOUR = 5
SIGN_UP = "signup"
FORGOT = "forgot"
EMAIL_CHANGE = "attr:email"


def _digest(call: Call, pool_id: str, sub: str, purpose: str, code: str) -> str:
    message = f"{pool_id}|{sub}|{purpose}|{code}".encode()
    return hmac.new(digest_key(call.settings), message, hashlib.sha256).hexdigest()


def mask(address: str) -> str:
    """The address as Cognito shows it to a caller: the first letter of each part only."""
    local, _, domain = address.partition("@")
    return f"{local[:1]}***@{domain[:1]}***"


def _refuse_if_off() -> None:
    if not amazon_settings().identity_amazon_email:
        raise Refused(
            "CodeDeliveryFailureException",
            "Codes cannot be sent on this machine: sending mail is off.",
            400,
        )


def blank() -> dict[str, str]:
    """The delivery details of a code that was not sent, for a pool that hides its accounts."""
    return {"Destination": "", "DeliveryMedium": "EMAIL", "AttributeName": "email"}


async def _sender_or_refuse(call: Call, pool_id: str, sub: str, purpose: str) -> Sender:
    """Refuses before anything is written. Six digits take five tries, so without a limit on
    asking, a caller could ask again and again until one guess is right."""
    _refuse_if_off()
    if call.mailer is None:
        raise Refused(
            "CodeDeliveryFailureException",
            "Codes cannot be sent on this machine: the mail sender is not set up.",
            400,
        )
    asked = await call.session.scalar(
        select(func.count())
        .select_from(CognitoCode)
        .where(CognitoCode.pool_id == pool_id, CognitoCode.sub == sub)
        .where(CognitoCode.purpose == purpose)
        .where(CognitoCode.created_at >= call.now - timedelta(hours=1))
    )
    if (asked or 0) >= MAX_SENDS_PER_HOUR:
        raise Refused(
            "LimitExceededException", "Too many codes were asked for. Try again later.", 400
        )
    return call.mailer


async def send(
    call: Call, pool: CognitoPool, sub: str, address: str, purpose: str, subject: str
) -> dict[str, str]:
    """Makes a code, keeps its HMAC, and mails it. Returns Cognito's delivery details."""
    sender = await _sender_or_refuse(call, pool.id, sub, purpose)
    code = f"{secrets.randbelow(10**6):06d}"
    expires = call.now + timedelta(minutes=amazon_settings().identity_amazon_code_minutes)
    # Older codes for the same purpose stop counting: only the newest one is good.
    await call.session.execute(
        update(CognitoCode)
        .where(CognitoCode.pool_id == pool.id, CognitoCode.sub == sub)
        .where(CognitoCode.purpose == purpose, CognitoCode.used.is_(False))
        .values(used=True)
    )
    call.session.add(
        CognitoCode(
            pool_id=pool.id,
            sub=sub,
            purpose=purpose,
            digest=_digest(call, pool.id, sub, purpose, code),
            created_at=call.now,
            expires_at=expires,
        )
    )
    await call.session.flush()
    minutes = amazon_settings().identity_amazon_code_minutes
    text = f"Your code is {code}. It lasts {minutes} minutes."
    await sender.send(
        Email(sender=call.settings.email_from, to=address, subject=subject, text=text)
    )
    return {"Destination": mask(address), "DeliveryMedium": "EMAIL", "AttributeName": "email"}


async def send_for(
    call: Call,
    pool: CognitoPool,
    sub: str,
    address: str,
    purpose: str,
    subject: str,
    hidden: bool,
) -> dict[str, str]:
    """As `send`. Where the pool hides whether an account exists, a refusal gets the same blank
    answer a sent code gets, so a caller cannot tell an account from a missing one."""
    if not hidden:
        return await send(call, pool, sub, address, purpose, subject)
    try:
        return await send(call, pool, sub, address, purpose, subject)
    except Refused:
        return blank()


async def _latest(
    session: AsyncSession, pool_id: str, sub: str, purpose: str
) -> CognitoCode | None:
    # No lock is taken: a wrong try is counted in its own transaction (keep_failure).
    return await session.scalar(
        select(CognitoCode)
        .where(CognitoCode.pool_id == pool_id, CognitoCode.sub == sub)
        .where(CognitoCode.purpose == purpose, CognitoCode.used.is_(False))
        .order_by(CognitoCode.id.desc())
        .limit(1)
    )


async def check(call: Call, pool_id: str, sub: str, purpose: str, code: str) -> None:
    """Takes the code if it is right. Raises Cognito's refusal if it is not, and counts the try."""
    row = await _latest(call.session, pool_id, sub, purpose)
    if row is None:
        raise Refused("CodeMismatchException", "Invalid verification code provided, try again.")
    if row.expires_at <= call.now:
        raise Refused("ExpiredCodeException", "Invalid code provided, please request a code again.")
    if row.attempts >= MAX_TRIES:
        raise Refused(
            "TooManyFailedAttemptsException",
            "Too many failed attempts. Ask for a new code.",
        )
    if not hmac.compare_digest(row.digest, _digest(call, pool_id, sub, purpose, code)):
        await keep_failure(call, _count(row.id))
        raise Refused("CodeMismatchException", "Invalid verification code provided, try again.")
    # One statement: when two calls race, only one finds the code still unused.
    taken = await call.session.scalar(
        update(CognitoCode)
        .where(CognitoCode.id == row.id, CognitoCode.used.is_(False))
        .values(used=True)
        .returning(CognitoCode.id)
    )
    if taken is None:
        raise Refused("CodeMismatchException", "Invalid verification code provided, try again.")


def _count(code_id: int) -> Callable[[AsyncSession], Awaitable[None]]:
    async def add(session: AsyncSession) -> None:
        await session.execute(
            update(CognitoCode)
            .where(CognitoCode.id == code_id)
            .values(attempts=CognitoCode.attempts + 1)
        )

    return add
