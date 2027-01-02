"""Mail that a signed-in client sends (ports 587 and 465). The SMTP dialogue is in smtpd.py.

A client may send only as its own address or as an alias that points to it. The From header must
use the domain of the sending address, so that a client cannot send as someone else's domain. A
sending limit per mailbox per hour stops a stolen password from sending spam at full speed.
Missing Date and Message-ID headers are added, a Received header is put on top, and the message
is DKIM-signed when its domain has a key. Mail for a mailbox here is stored directly in that
mailbox. Everything else is queued, with one row per recipient, and the client gets 250 only
after the queue rows are committed.
"""

import email.utils
import secrets
from dataclasses import dataclass
from datetime import datetime, timedelta

from sqlalchemy.ext.asyncio import AsyncSession

from app.mailserver import accounts, dkim, domains, message, queue, spam, storage
from app.mailserver.settings_mail import MailserverSettings
from app.mailserver.tables_mail import MailAccount

MAX_RECIPIENTS = 100
MAX_RECEIVED = 50
WINDOW = timedelta(hours=1)


@dataclass(frozen=True)
class Reply:
    code: int
    text: str


@dataclass(frozen=True)
class Request:
    sender: str
    recipients: tuple[queue.Recipient, ...]
    ret: str | None
    envid: str | None
    client_name: str


def _clean(value: str) -> str:
    """A client's name goes into a header. Line breaks and control characters are removed."""
    return "".join(ch for ch in value if ch.isprintable() and ch not in '();"\\')[:253] or "unknown"


async def check_sender(session: AsyncSession, account: MailAccount, sender: str) -> Reply | None:
    """Answer MAIL FROM. A null sender is refused here, because a client must name itself."""
    if not sender or not await accounts.sender_allowed(session, account, sender):
        return Reply(553, "5.7.1 you may not send mail as that address")
    return None


async def check_recipient(recipient: str, count: int) -> Reply | None:
    """Answer RCPT TO. Any address may be a recipient, but the count per message is limited."""
    if count >= MAX_RECIPIENTS:
        return Reply(452, "4.5.3 too many recipients in this message")
    try:
        accounts.parse_address(recipient)
    except accounts.AccountError:
        return Reply(501, "5.1.3 the address is not valid")
    return None


async def sending_allowed(
    session: AsyncSession, settings: MailserverSettings, account: MailAccount, now: datetime
) -> Reply | None:
    """Count this send against the hourly limit of the mailbox."""
    if not await spam.take(session, f"send:{account.id}", settings.sends_per_hour, now, WINDOW):
        return Reply(451, "4.7.1 the sending limit for this hour is reached, try again later")
    return None


def _headers(raw: bytes, settings: MailserverSettings, request: Request, now: datetime) -> bytes:
    """Add the headers a sending server adds: Received on top, and Date and Message-ID when
    missing."""
    additions = [
        f"Received: from {_clean(request.client_name)} by {settings.hostname} with ESMTPSA; "
        f"{email.utils.format_datetime(now)}\r\n"
    ]
    if not message.values(raw, "Date"):
        additions.append(f"Date: {email.utils.format_datetime(now)}\r\n")
    if not message.values(raw, "Message-ID"):
        domain = request.sender.rpartition("@")[2].lower()
        additions.append(f"Message-ID: <{secrets.token_hex(16)}@{domain}>\r\n")
    return "".join(additions).encode("utf-8") + raw


async def _sign(
    session: AsyncSession, settings: MailserverSettings, raw: bytes, domain: str, now: datetime
) -> bytes:
    """Sign with the sender domain's DKIM key. A domain without a key sends the message unsigned."""
    row = await accounts.domain_row(session, domain)
    if row is None or row.dkim_private is None:
        return raw
    secret = settings.key_secret.get_secret_value() if settings.key_secret else None
    try:
        selector, key = domains.signing_key(row, secret)
    except domains.DomainError:
        return raw
    return dkim.sign(raw, domain, selector, key, int(now.timestamp()))


async def accept(
    session: AsyncSession,
    settings: MailserverSettings,
    account: MailAccount,
    request: Request,
    raw: bytes,
    now: datetime,
) -> Reply:
    """Store or queue the message. The caller commits, and only then sends the 250 reply."""
    limited = await sending_allowed(session, settings, account, now)
    if limited is not None:
        return limited
    if message.received_count(raw) > MAX_RECEIVED:
        return Reply(554, "5.4.6 the message has passed through too many servers")
    sender_domain = request.sender.rpartition("@")[2].lower()
    if message.from_domain(raw) != sender_domain:
        return Reply(553, "5.7.1 the From address must use the domain of the sending address")
    stamped = _headers(raw, settings, request, now)
    signed = await _sign(session, settings, stamped, sender_domain, now)
    remote: list[queue.Recipient] = []
    try:
        seen: set[str] = set()
        for recipient in request.recipients:
            resolved = await accounts.resolve(session, recipient.address)
            if isinstance(resolved, accounts.Local):
                key = f"mailbox:{resolved.account.id}"
            elif isinstance(resolved, accounts.Forward):
                key = f"address:{resolved.target}"
            else:
                key = f"address:{recipient.address.lower()}"
            if key in seen:
                # A recipient given twice gets one copy, not two.
                continue
            seen.add(key)
            if isinstance(resolved, accounts.Local):
                await storage.append(session, resolved.account.id, "INBOX", signed, (), now)
            elif isinstance(resolved, accounts.Forward):
                remote.append(queue.Recipient(resolved.target, recipient.notify, recipient.orcpt))
            else:
                remote.append(recipient)
        await storage.append(session, account.id, "Sent", signed, ("\\Seen",), now)
    except storage.StorageError as error:
        await session.rollback()
        return Reply(452, f"4.2.2 {error}")
    if remote:
        await queue.enqueue(
            session,
            account_id=account.id,
            sender=request.sender,
            recipients=remote,
            raw=signed,
            ret=request.ret,
            envid=request.envid,
            now=now,
        )
    return Reply(250, "2.0.0 accepted and queued")
