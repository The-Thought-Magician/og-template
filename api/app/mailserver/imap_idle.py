"""IDLE of IMAP: tell a waiting client about changes to its account, until it sends DONE.

The server checks the account's modification sequence every few seconds (MAILSERVER_IMAP_POLL_
SECONDS). It is a poll, not a push, because the database has no push channel in this part. A
change made by another connection is seen at the next check, so the delay is at most that many
seconds. Each check is one short transaction.
"""

import asyncio
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.mailserver import storage
from app.mailserver.imap_mailbox import uid_set
from app.mailserver.imap_wire import ProtocolError, flag_list, read_line, untagged
from app.mailserver.tables_imap import MailExpunged
from app.mailserver.tables_mail import MailAccount, MailFolder


@dataclass(frozen=True)
class Snap:
    """What the client was last told: the account's modseq, the next UID, and the message count."""

    modseq: int
    uidnext: int
    exists: int


class Watch:
    """Finds what changed since the last check. With no folder selected, nothing is reported."""

    def __init__(
        self,
        sessions: async_sessionmaker,
        account_id: UUID,
        folder_id: UUID | None,
        qresync: bool,
    ) -> None:
        self.sessions = sessions
        self.account_id = account_id
        self.folder_id = folder_id
        self.qresync = qresync
        self.last: Snap | None = None

    async def start(self) -> None:
        async with self.sessions() as db:
            async with db.begin():
                self.last = await self._snapshot(db)

    async def _snapshot(self, db: AsyncSession) -> Snap:
        account = await db.get(MailAccount, self.account_id)
        if account is None:
            raise storage.StorageError("the mailbox does not exist")
        if self.folder_id is None:
            return Snap(account.modseq, account.next_uid, 0)
        row = await db.get(MailFolder, self.folder_id)
        if row is None:
            raise storage.StorageError("the folder was removed, so select it again")
        counts = await storage.counts(db, row)
        return Snap(account.modseq, counts["uidnext"], counts["messages"])

    async def changes(self) -> list[bytes]:
        """The lines that bring the client up to date, or none when nothing changed."""
        if self.last is None:
            raise ProtocolError("IDLE was not started")
        async with self.sessions() as db:
            async with db.begin():
                account = await db.get(MailAccount, self.account_id)
                if account is None or self.folder_id is None or account.modseq == self.last.modseq:
                    return []
                lines, now = await self._diff(db, account, self.last)
        self.last = now
        return lines

    async def _diff(
        self, db: AsyncSession, account: MailAccount, last: Snap
    ) -> tuple[list[bytes], Snap]:
        row = await db.get(MailFolder, self.folder_id)
        if row is None:
            raise storage.StorageError("the folder was removed, so select it again")
        # Only UIDs the client was told about: a message made and removed since the last check is
        # unknown to the client, so reporting its removal would give it a number it does not hold.
        removed = sorted(
            set(
                await db.scalars(
                    select(MailExpunged.uid).where(
                        MailExpunged.folder_id == row.id,
                        MailExpunged.modseq > last.modseq,
                        MailExpunged.uid < last.uidnext,
                    )
                )
            )
        )
        # The index only: a change check must not load every message body into memory.
        items = await storage.index_rows(db, row)
        lines: list[bytes] = []
        if removed:
            lines.extend(self._removals(items, removed, last.uidnext))
        if len(items) != last.exists:
            lines.append(untagged(str(len(items)).encode("ascii"), b"EXISTS"))
        for seq, item in enumerate(items, start=1):
            if item.uid < last.uidnext and item.modseq > last.modseq:
                flags = flag_list(item.flags)
                lines.append(untagged(str(seq).encode("ascii"), b"FETCH (FLAGS " + flags + b")"))
        now = Snap(account.modseq, account.next_uid, len(items))
        return lines, now

    def _removals(
        self, items: list[storage.IndexRow], removed: list[int], uidnext: int
    ) -> list[bytes]:
        """VANISHED for QRESYNC clients, otherwise EXPUNGE with the numbers the client holds."""
        if self.qresync:
            return [untagged(b"VANISHED", uid_set(removed))]
        old = sorted({item.uid for item in items if item.uid < uidnext} | set(removed))
        lines: list[bytes] = []
        gone = 0
        for seq, uid in enumerate(old, start=1):
            if uid in removed:
                lines.append(untagged(str(seq - gone).encode("ascii"), b"EXPUNGE"))
                gone += 1
        return lines


async def wait(
    reader: asyncio.StreamReader,
    send: Callable[[bytes], Awaitable[None]],
    check: Callable[[], Awaitable[list[bytes]]],
    poll_seconds: float,
    limit_seconds: float,
) -> str:
    """Wait for DONE or the time limit. Returns "done" or "timeout". Other input is a protocol
    error."""
    loop = asyncio.get_running_loop()
    deadline = loop.time() + limit_seconds
    reply = asyncio.ensure_future(read_line(reader))
    try:
        while True:
            pause = min(poll_seconds, max(deadline - loop.time(), 0.0))
            finished, _ = await asyncio.wait({reply}, timeout=pause)
            if finished:
                if reply.result().strip().upper() != b"DONE":
                    raise ProtocolError("IDLE ends only with DONE")
                return "done"
            lines = await check()
            if lines:
                await send(b"".join(lines))
            if loop.time() >= deadline:
                return "timeout"
    finally:
        reply.cancel()
        # Wait until the read has stopped, so the next command can read the same stream.
        await asyncio.wait({reply})
