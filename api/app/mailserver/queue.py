"""The outbound queue: one row per recipient, retried on a schedule, with notices when it ends.

A message is stored in the queue before the client gets its 250 reply, so a restart loses nothing.
A worker takes due rows with `FOR UPDATE SKIP LOCKED` and marks them leased for a while. The
send happens outside the transaction, and the result is written in a second transaction. If the
worker dies in between, the lease runs out and another worker sends the row again, so a
recipient can, in rare cases, get a message twice (the usual at-least-once trade-off).

Retries wait 5, 15, 30, 60, 120, 240 and 360 minutes, then every 6 hours, until the message is
older than MAILSERVER_GIVE_UP_DAYS. Mail for a mailbox on this server is stored directly, with no
network step. Notices follow the client's NOTIFY list, and FAILURE is the default.
"""

import asyncio
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from uuid import UUID

from sqlalchemy import or_, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.mailserver import accounts, bounce, storage
from app.mailserver.delivery import Deferred, Delivered, Failed, Outcome, deliver
from app.mailserver.mta_sts import Sts
from app.mailserver.resolver import Lookup
from app.mailserver.settings_mail import MailserverSettings
from app.mailserver.tables_mail import MailOutbound

RETRY_MINUTES = (5, 15, 30, 60, 120, 240, 360)
LEASE = timedelta(minutes=10)
BATCH = 50
IDLE_SECONDS = 30.0


@dataclass(frozen=True)
class Job:
    """A queue row, copied out of the database so that it can be used after the commit."""

    id: UUID
    account_id: UUID | None
    sender: str
    recipient: str
    raw: bytes
    notify: str | None
    ret: str | None
    envid: str | None
    orcpt: str | None
    attempts: int
    created_at: datetime


def _domain(address: str) -> str:
    return address.rpartition("@")[2].lower()


@dataclass(frozen=True)
class Recipient:
    address: str
    notify: str | None = None
    orcpt: str | None = None


def retry_at(attempts: int, now: datetime) -> datetime:
    """When the next try is, after the attempt number `attempts` (1 for the first retry)."""
    step = RETRY_MINUTES[min(max(attempts - 1, 0), len(RETRY_MINUTES) - 1)]
    return now + timedelta(minutes=step)


def _wanted(job: Job, kind: str) -> bool:
    """Whether a notice is sent for this job. Only a signed-in client's mail gets one.

    Mail from other servers, and forwarded mail, has a sender that may be forged. A notice to it
    would be backscatter, so it gets none. A message with an empty sender gets none either.
    """
    if job.account_id is None or not job.sender:
        return False
    values = set((job.notify or "FAILURE").upper().split(","))
    if "NEVER" in values:
        return False
    return kind in values


def _job(row: MailOutbound) -> Job:
    return Job(
        id=row.id,
        account_id=row.account_id,
        sender=row.sender,
        recipient=row.recipient,
        raw=row.raw,
        notify=row.dsn_notify,
        ret=row.dsn_ret,
        envid=row.dsn_envid,
        orcpt=row.dsn_orcpt,
        attempts=row.attempts,
        created_at=row.created_at,
    )


async def enqueue(
    session: AsyncSession,
    *,
    account_id: UUID | None,
    sender: str,
    recipients: list[Recipient],
    raw: bytes,
    ret: str | None,
    envid: str | None,
    now: datetime,
) -> list[MailOutbound]:
    """Store one row per recipient. The caller commits, and only then answers the client."""
    rows: list[MailOutbound] = []
    for recipient in recipients:
        row = MailOutbound(
            account_id=account_id,
            sender=sender,
            recipient=recipient.address,
            recipient_domain=recipient.address.rpartition("@")[2].lower(),
            raw=raw,
            dsn_ret=ret,
            dsn_envid=envid,
            dsn_notify=recipient.notify,
            dsn_orcpt=recipient.orcpt,
            status="queued",
            attempts=0,
            next_attempt_at=now,
            created_at=now,
        )
        session.add(row)
        rows.append(row)
    await session.flush()
    return rows


async def lease(session: AsyncSession, now: datetime, limit: int = BATCH) -> list[Job]:
    """Take due rows and mark them leased. Rows locked by another worker are skipped."""
    rows = list(
        await session.scalars(
            select(MailOutbound)
            .where(
                MailOutbound.status == "queued",
                MailOutbound.next_attempt_at <= now,
                or_(MailOutbound.leased_until.is_(None), MailOutbound.leased_until < now),
            )
            .order_by(MailOutbound.next_attempt_at)
            .limit(limit)
            .with_for_update(skip_locked=True)
        )
    )
    jobs = []
    for row in rows:
        row.leased_until = now + LEASE
        jobs.append(_job(row))
    await session.flush()
    return jobs


def _notice(
    job: Job, kind: str, diagnostic: str, settings: MailserverSettings, now: datetime
) -> MailOutbound:
    """A queued notice to the sender of the job. Its own sender is empty, so it gets no notice."""
    body = bounce.build(
        action=kind,
        hostname=settings.hostname,
        recipient=job.recipient,
        sender=job.sender,
        orcpt=job.orcpt,
        diagnostic=diagnostic,
        original=job.raw,
        ret=job.ret,
        arrival=job.created_at,
        now=now,
    )
    return MailOutbound(
        account_id=None,
        sender="",
        recipient=job.sender,
        recipient_domain=job.sender.rpartition("@")[2].lower(),
        raw=body,
        status="queued",
        attempts=0,
        next_attempt_at=now,
        created_at=now,
    )


async def record(
    session: AsyncSession,
    job: Job,
    outcome: Outcome,
    settings: MailserverSettings,
    now: datetime,
) -> None:
    """Keep the result of one attempt and queue any notice it calls for. Caller commits."""
    row = await session.get(MailOutbound, job.id)
    if row is None:
        return
    row.leased_until = None
    if isinstance(outcome, Delivered):
        row.status = "sent"
        row.used_tls = outcome.tls
        row.finished_at = now
        row.last_error = None
        if _wanted(job, "SUCCESS"):
            session.add(_notice(job, "delivered", f"sent via {outcome.host}", settings, now))
        await session.flush()
        return
    row.attempts = job.attempts + 1
    row.last_error = outcome.reason[:500]
    too_old = now - job.created_at >= timedelta(days=settings.give_up_days)
    if isinstance(outcome, Failed) or too_old:
        row.status = "failed"
        row.finished_at = now
        if _wanted(job, "FAILURE"):
            session.add(_notice(job, "failed", outcome.reason, settings, now))
    else:
        row.next_attempt_at = retry_at(row.attempts, now)
        if row.attempts == 1 and isinstance(outcome, Deferred) and _wanted(job, "DELAY"):
            session.add(_notice(job, "delayed", outcome.reason, settings, now))
    await session.flush()


@dataclass
class Worker:
    """Sends due rows. `run_once` does one batch. `run` loops until the stop event is set."""

    sessions: async_sessionmaker[AsyncSession]
    settings: MailserverSettings
    lookup: Lookup
    sts: Sts
    clock: Callable[[], datetime] = lambda: datetime.now(UTC)

    async def _send(self, job: Job, now: datetime) -> Outcome:
        """Store the message in a local mailbox, or send it on to the address it is for."""
        async with self.sessions() as session:
            resolved = await accounts.resolve(session, job.recipient)
            if resolved is None and await accounts.served(session, _domain(job.recipient)):
                # Sending it to our own server would loop, so the mailbox is reported as gone.
                return Failed("no such user here")
            if isinstance(resolved, accounts.Local):
                try:
                    await storage.append(session, resolved.account.id, "INBOX", job.raw, (), now)
                except storage.StorageError as error:
                    await session.rollback()
                    return Deferred(str(error))
                await session.commit()
                return Delivered(tls=False, host="local")
        target = resolved.target if isinstance(resolved, accounts.Forward) else job.recipient
        return await deliver(job.sender, target, job.raw, self.settings, self.lookup, self.sts)

    async def run_once(self) -> int:
        """Send one batch. Returns how many rows were taken."""
        now = self.clock()
        async with self.sessions() as session:
            jobs = await lease(session, now)
            await session.commit()
        for job in jobs:
            outcome = await self._send(job, now)
            async with self.sessions() as session:
                await record(session, job, outcome, self.settings, now)
                await session.commit()
        return len(jobs)

    async def run(self, stop: asyncio.Event) -> None:
        while not stop.is_set():
            taken = await self.run_once()
            if taken == 0:
                try:
                    await asyncio.wait_for(stop.wait(), timeout=IDLE_SECONDS)
                except TimeoutError:
                    pass
