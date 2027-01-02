"""Once a day, the upkeep of the mail tables: old greylist rows, old rate windows and the history
of removed UIDs. Each step runs in its own transaction, and a failure is logged by its kind only.
"""

import asyncio
import logging
from collections.abc import Callable
from datetime import UTC, datetime

from sqlalchemy.ext.asyncio import async_sessionmaker

from app.mailserver import imap_changes, spam
from app.mailserver.settings_imap import ImapSettings
from app.mailserver.settings_mail import MailserverSettings

log = logging.getLogger(__name__)
DAY_SECONDS = 24 * 60 * 60


async def run_once(
    sessions: async_sessionmaker, mail: MailserverSettings, imap: ImapSettings, now: datetime
) -> None:
    """One pass. Each step commits on its own, so one failing step does not undo the others."""
    async with sessions() as session:
        await spam.prune_greylist(session, now, mail)
        await spam.prune(session, now)
        await session.commit()
    async with sessions() as session:
        await imap_changes.prune_history(session, now, imap.expunge_history_days)
        await session.commit()


async def run(
    sessions: async_sessionmaker,
    mail: MailserverSettings,
    imap: ImapSettings,
    stop: asyncio.Event,
    clock: Callable[[], datetime] = lambda: datetime.now(UTC),
) -> None:
    """Run the upkeep once a day until the stop event is set."""
    while not stop.is_set():
        try:
            await run_once(sessions, mail, imap, clock())
        except Exception as error:  # The database is away. Try again tomorrow.
            log.error("mail upkeep failed: %s", type(error).__name__)
        try:
            await asyncio.wait_for(stop.wait(), timeout=DAY_SECONDS)
        except TimeoutError:
            pass
