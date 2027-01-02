"""Lockout after wrong tries: passwords, codes and second factors, counted per email in a project.

A wrong try that ends the window's tries locks the email for a while. The count is written in the
same transaction as the refusal, so the handler returns the refusal instead of raising it: a raised
refusal would undo the count.
"""

from datetime import datetime, timedelta

from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.cloud.call import Refused
from app.cloud.identity.settings_google import IdentityGoogleSettings
from app.cloud.identity.tables_google import CloudIdentityAttempt

LOCKED = Refused(
    "TOO_MANY_ATTEMPTS_TRY_LATER",
    "Too many wrong tries for this account. Wait a while, then try again.",
    400,
)


def _window(settings: IdentityGoogleSettings) -> timedelta:
    return timedelta(minutes=settings.identity_google_lock_minutes)


async def _row(session: AsyncSession, project: str, email: str) -> CloudIdentityAttempt | None:
    return await session.get(CloudIdentityAttempt, (project, email), with_for_update=True)


async def guard(session: AsyncSession, project: str, email: str, now: datetime) -> None:
    """Raises LOCKED while the email is locked."""
    row = await _row(session, project, email)
    if row is not None and row.locked_until is not None and row.locked_until > now:
        raise LOCKED


async def wrong(
    session: AsyncSession,
    project: str,
    email: str,
    now: datetime,
    settings: IdentityGoogleSettings | None = None,
) -> bool:
    """Counts one wrong try. Returns True when this try locked the email."""
    settings = settings or IdentityGoogleSettings()
    window = _window(settings)
    row = await _row(session, project, email)
    if row is None:
        row = CloudIdentityAttempt(project=project, email=email, failures=0, window_start=now)
        try:
            async with session.begin_nested():
                session.add(row)
                await session.flush()
        except IntegrityError:
            # Another try made the row first: count on that one, under its lock.
            row = await _row(session, project, email)
            assert row is not None
    if now - row.window_start > window:
        row.window_start = now
        row.failures = 0
    row.failures += 1
    if row.failures < settings.identity_google_lock_tries:
        return False
    row.locked_until = now + window
    row.failures = 0
    row.window_start = now
    return True


async def clear(session: AsyncSession, project: str, email: str) -> None:
    """A right try ends the count."""
    row = await _row(session, project, email)
    if row is not None:
        await session.delete(row)
