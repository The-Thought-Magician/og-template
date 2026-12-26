"""Collects received mail into the database and forwards it. `python -m app.mail` runs both.

Logs hold ids and codes only, never addresses, subjects or content.
"""

import argparse
import asyncio
import logging
import signal
import smtplib
import sys
from dataclasses import dataclass
from datetime import UTC, datetime, time, timedelta
from socket import socket
from typing import cast
from uuid import UUID

import httpx
from sqlalchemy import func, select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from app.config import Settings
from app.forwarded import addressed_to, rewrite, summary
from app.models import MailMessage
from app.platforms import PlatformError, connect
from app.platforms.email import smtp
from app.platforms.inbox import Received, Source, Unfetchable

log = logging.getLogger("app.mail")
Sessions = async_sessionmaker[AsyncSession]
EVERY = 30.0
FIRST_WAIT = timedelta(minutes=1)
LONGEST_WAIT = timedelta(hours=6)
GIVE_UP = timedelta(days=5)
# A large mail takes long to upload, and giving up on a late answer would send it again.
# RFC 5321 asks for 10 minutes. TimeoutStopSec in deploy/og-mail.service stays above it.
SEND_TIMEOUT = 600


@dataclass(frozen=True)
class Route:
    addresses: frozenset[str]
    forward_to: str
    smtp: smtp.Settings


async def save(
    sessions: Sessions, source: str, received: Received, keep_only: bool = False
) -> None:
    """Store a message. One that is already stored is left as it is."""
    sender, subject = summary(received.raw)
    values: dict[str, object] = {
        "source": source,
        "source_id": received.id,
        # Postgres refuses a NUL or half a character pair in text, and broken mail can hold both.
        "recipients": [
            address.replace("\0", "").encode(errors="ignore").decode()
            for address in received.recipients
        ],
        "sender": sender,
        "subject": subject,
        "raw": received.raw,
    }
    if keep_only:
        values["next_attempt_at"] = None
    async with sessions.begin() as session:
        await session.execute(
            insert(MailMessage)
            .values(values)
            .on_conflict_do_nothing(index_elements=["source", "source_id"])
        )


async def _unknown(sessions: Sessions, name: str, source: Source, stop: asyncio.Event) -> list[str]:
    """Ids not stored yet, newest first. Empty when stopped, as a partial list leaves a gap."""
    new: list[str] = []
    async for page in source.pages():
        if stop.is_set():
            return []
        async with sessions() as session:
            stored = set(
                await session.scalars(
                    select(MailMessage.source_id).where(
                        MailMessage.source == name, MailMessage.source_id.in_(page)
                    )
                )
            )
        found = [message_id for message_id in page if message_id not in stored]
        if not found:
            break
        new += found
    return list(dict.fromkeys(new))


async def collect(sessions: Sessions, name: str, source: Source, stop: asyncio.Event) -> None:
    """Store what is new, oldest first.

    What is stored is then always older than what is missing, so the list can be read newest first
    and left at the first page that is all stored. That holds after a crash too.
    """
    for message_id in reversed(await _unknown(sessions, name, source, stop)):
        if stop.is_set():
            return
        try:
            received = await source.fetch(message_id)
        except Unfetchable as error:
            log.warning(
                "mail %s cannot be fetched: %s %s", message_id, error.http_status, error.code
            )
            await save(sessions, name, Received(message_id, [], b""), keep_only=True)
        else:
            await save(sessions, name, received)


def _send(route: Route, sender: str, message: bytes) -> None:
    accepted = False
    try:
        with smtp.session(route.smtp) as server:
            cast(socket, server.sock).settimeout(SEND_TIMEOUT)
            eight_bit = not message.isascii() and server.has_extn("8bitmime")
            options = ["BODY=8BITMIME"] if eight_bit else []
            server.sendmail(sender, [route.forward_to], message, options)
            accepted = True
    except (smtplib.SMTPException, OSError):
        # A failed goodbye after the server took the message must not send it again.
        if not accepted:
            raise


def _replies(error: Exception) -> list[tuple[int, bytes | str]]:
    if isinstance(error, smtplib.SMTPRecipientsRefused):
        return list(error.recipients.values())
    if isinstance(error, smtplib.SMTPResponseException):
        return [(error.smtp_code, error.smtp_error)]
    return []


def _says(error: Exception, *words: str) -> bool:
    # Resend does not document its SMTP replies for a quota or rate limit, so the words decide.
    return any(word in str(text).lower() for _, text in _replies(error) for word in words)


def _refused_for_good(error: Exception) -> bool:
    """A 5xx about this message. A failed login or TLS start is a setup fault, not this."""
    about_message = (
        smtplib.SMTPRecipientsRefused,
        smtplib.SMTPSenderRefused,
        smtplib.SMTPDataError,
    )
    if not isinstance(error, about_message) or _says(error, "rate limit", "too many requests"):
        return False
    return all(code >= 500 for code, _ in _replies(error))


def _wait(attempt: int) -> timedelta:
    wait = FIRST_WAIT
    for _ in range(attempt - 1):
        wait = min(wait * 2, LONGEST_WAIT)
    return wait


def _waited(attempts: int) -> timedelta:
    return sum((_wait(attempt) for attempt in range(1, attempts + 1)), timedelta())


async def _wait_for_midnight(session: AsyncSession) -> None:
    """A quota is for the whole account, so every waiting message waits with this one."""
    tomorrow = datetime.now(UTC).date() + timedelta(days=1)
    after_midnight = datetime.combine(tomorrow, time(minute=1), UTC)
    waiting = (
        select(MailMessage.id)
        .where(MailMessage.next_attempt_at < after_midnight, MailMessage.forwarded_at.is_(None))
        .with_for_update(skip_locked=True)
    )
    await session.execute(
        update(MailMessage)
        .where(MailMessage.id.in_(waiting))
        .values(next_attempt_at=after_midnight)
    )


def _failed(row_id: UUID, error: Exception) -> None:
    codes = [code for code, _ in _replies(error)]
    log.warning("mail %s not sent: %s %s", row_id, type(error).__name__, codes)


async def _forward_one(session: AsyncSession, row: MailMessage, route: Route) -> None:
    our = addressed_to(row.recipients, route.addresses)
    try:
        message = rewrite(row.raw, our, route.addresses) if our else None
    except Exception as error:  # Whatever a strange message does, the next one must still go.
        _failed(row.id, error)
        message = None
    if our is None or message is None:
        row.next_attempt_at = None
        log.info("mail %s is kept and not forwarded", row.id)
        return
    try:
        await asyncio.to_thread(_send, route, our, message)
    except Exception as error:
        _failed(row.id, error)
        if _says(error, "quota"):
            await _wait_for_midnight(session)
            return
        row.attempts += 1
        if _refused_for_good(error) or _waited(row.attempts) >= GIVE_UP:
            row.next_attempt_at = None
            log.error("mail %s is given up", row.id)
        else:
            row.next_attempt_at = datetime.now(UTC) + _wait(row.attempts)
    else:
        row.forwarded_at = datetime.now(UTC)
        row.next_attempt_at = None
        log.info("mail %s forwarded", row.id)


async def forward(sessions: Sessions, route: Route, stop: asyncio.Event) -> None:
    """Send each message that is due. The row lock keeps a second run from sending it too."""
    due = (
        select(MailMessage)
        .where(MailMessage.next_attempt_at <= func.now())
        .order_by(MailMessage.received_at, MailMessage.id)
        .limit(1)
        .with_for_update(skip_locked=True)
    )
    while not stop.is_set():
        async with sessions.begin() as session:
            row = await session.scalar(due)
            if row is None:
                return
            await _forward_one(session, row, route)


def _route(settings: Settings, http: httpx.AsyncClient) -> Route:
    addresses = frozenset(
        part.strip().lower() for part in settings.mail_addresses.split(",") if part.strip()
    )
    needed = {
        "INBOX_PROVIDER": settings.inbox_provider,
        "MAIL_ADDRESSES": addresses,
        "MAIL_FORWARD_TO": settings.mail_forward_to,
    }
    missing = [name for name, value in needed.items() if not value]
    if missing or not settings.mail_forward_to:
        raise ValueError(f"Set these mail settings: {', '.join(missing)}.")
    if settings.mail_forward_to.lower() in addresses:
        raise ValueError("MAIL_FORWARD_TO must not be one of MAIL_ADDRESSES.")
    server = connect("email", "smtp", http, smtp.Smtp).settings
    return Route(addresses, settings.mail_forward_to, server)


async def run(settings: Settings, stop: asyncio.Event, *, once: bool) -> int:
    """Collect and forward until stopped. With `once`, 1 means a step failed."""
    engine = create_async_engine(
        settings.database_url,
        hide_parameters=True,
        pool_pre_ping=True,
        connect_args={"connect_timeout": 10},
    )
    sessions = async_sessionmaker(engine, expire_on_commit=False)
    async with httpx.AsyncClient(timeout=30) as http:
        route = _route(settings, http)
        name = settings.inbox_provider or ""
        source = connect("inbox", name, http, Source)
        while True:
            failed = False
            steps = {
                "collect": lambda: collect(sessions, name, source, stop),
                "forward": lambda: forward(sessions, route, stop),
            }
            for step, work in steps.items():
                try:
                    await work()
                except PlatformError as error:
                    failed = True
                    log.error(
                        "%s failed: %s %s %s", step, error.platform, error.http_status, error.code
                    )
                except Exception as error:  # The database or network is away. Try next round.
                    failed = True
                    log.error("%s failed: %s", step, type(error).__name__)
            if once or stop.is_set():
                break
            try:
                await asyncio.wait_for(stop.wait(), EVERY)
                break
            except TimeoutError:
                pass
    await engine.dispose()
    return int(once and failed)


async def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(prog="app.mail")
    parser.add_argument("--once", action="store_true", help="collect and forward once, then end")
    once = parser.parse_args(argv).once
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    # httpx logs full addresses, and the raw message address holds its signature.
    logging.getLogger("httpx").setLevel(logging.WARNING)
    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    for number in (signal.SIGTERM, signal.SIGINT):
        loop.add_signal_handler(number, stop.set)
    settings = Settings()  # pyright: ignore[reportCallIssue]  (values come from the environment)
    return await run(settings, stop, once=once)


if __name__ == "__main__":
    sys.exit(asyncio.run(main(sys.argv[1:])))
