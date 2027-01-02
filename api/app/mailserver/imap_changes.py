"""Commands that add or remove messages: COPY, MOVE, EXPUNGE, APPEND and CLOSE.

A removed UID is written to `mailsrv_expunged` with the modification sequence of the removal, so
that a QRESYNC client can be told about it later. Sequence numbers in the replies are counted
before the removal, one removed message at a time, as RFC 9051 asks.
"""

from datetime import datetime, timedelta
from typing import Any, cast
from uuid import UUID

from sqlalchemy import delete
from sqlalchemy.engine import CursorResult
from sqlalchemy.ext.asyncio import AsyncSession

from app.mailserver import storage
from app.mailserver.imap_mailbox import Selected, uid_set
from app.mailserver.imap_messages import load, pick
from app.mailserver.imap_wire import (
    Literal,
    ProtocolError,
    Result,
    in_set,
    parse_set,
    text,
    untagged,
)
from app.mailserver.tables_imap import MailExpunged
from app.mailserver.tables_mail import MailItem

DATE_FORMAT = "%d-%b-%Y %H:%M:%S %z"


def _copyuid(uidvalidity: int, source: list[int], target: list[int]) -> str:
    return (
        f"COPYUID {uidvalidity} {uid_set(source).decode('ascii')} {uid_set(target).decode('ascii')}"
    )


async def _record(
    db: AsyncSession, account_id: UUID, folder_id: UUID, uids: list[int], modseq: int
) -> None:
    for uid in uids:
        db.add(MailExpunged(account_id=account_id, folder_id=folder_id, uid=uid, modseq=modseq))
    await db.flush()


def _expunge_lines(items: list[MailItem], removed: set[int], qresync: bool) -> list[bytes]:
    """EXPUNGE lines with sequence numbers as they stand after each earlier removal, or VANISHED."""
    if qresync:
        return [untagged(b"VANISHED", uid_set(sorted(removed)))]
    lines: list[bytes] = []
    gone = 0
    for seq, item in enumerate(items, start=1):
        if item.uid in removed:
            lines.append(untagged(str(seq - gone).encode("ascii"), b"EXPUNGE"))
            gone += 1
    return lines


async def _remove(
    db: AsyncSession,
    account_id: UUID,
    selected: Selected,
    items: list[MailItem],
    targets: list[MailItem],
) -> Result:
    if not targets:
        return Result()
    uids = await storage.expunge(db, account_id, targets)
    account = await storage.lock_account(db, account_id)
    await _record(db, account_id, selected.folder_id, uids, account.modseq)
    return Result(lines=_expunge_lines(items, set(uids), selected.qresync))


async def expunge(
    db: AsyncSession,
    account_id: UUID,
    selected: Selected,
    uid_spec: str | None,
) -> Result:
    """EXPUNGE removes the \\Deleted messages. UID EXPUNGE (UIDPLUS) removes only the UIDs given."""
    if selected.read_only:
        raise storage.StorageError("the folder is open read-only")
    _, items = await load(db, selected)
    ranges = parse_set(uid_spec, 2**53) if uid_spec is not None else None
    targets = [
        item
        for item in items
        if "\\Deleted" in item.flags and (ranges is None or in_set(item.uid, ranges))
    ]
    return await _remove(db, account_id, selected, items, targets)


async def close_expunge(db: AsyncSession, account_id: UUID, selected: Selected) -> None:
    """CLOSE removes the \\Deleted messages without any reply lines."""
    if selected.read_only:
        return
    _, items = await load(db, selected)
    targets = [item for item in items if "\\Deleted" in item.flags]
    await _remove(db, account_id, selected, items, targets)


async def copy(
    db: AsyncSession,
    account_id: UUID,
    selected: Selected,
    args: list,
    uid_mode: bool,
) -> Result:
    """COPY. The reply carries COPYUID, so the client learns the new UIDs (UIDPLUS)."""
    if len(args) != 2:
        raise ProtocolError("COPY needs a set and a folder")
    spec = text(args[0])
    target = text(args[1])
    _, items = await load(db, selected)
    wanted = [item for _, item in pick(items, spec, uid_mode)]
    if not wanted:
        return Result()
    dest = await storage.folder(db, account_id, target)
    pairs = await storage.copy(db, account_id, wanted, target)
    code = _copyuid(dest.uidvalidity, [src for src, _ in pairs], [new.uid for _, new in pairs])
    return Result(code=code)


async def move(
    db: AsyncSession,
    account_id: UUID,
    selected: Selected,
    args: list,
    uid_mode: bool,
) -> Result:
    """MOVE (RFC 6851): the copy and the removal, with EXPUNGE lines and COPYUID."""
    if selected.read_only:
        raise storage.StorageError("the folder is open read-only")
    if len(args) != 2:
        raise ProtocolError("MOVE needs a set and a folder")
    spec = text(args[0])
    target = text(args[1])
    _, items = await load(db, selected)
    wanted = [item for _, item in pick(items, spec, uid_mode)]
    if not wanted:
        return Result()
    dest = await storage.folder(db, account_id, target)
    if dest.id == selected.folder_id:
        raise storage.StorageError("move the messages to another folder")
    pairs = await storage.move(db, account_id, wanted, target)
    account = await storage.lock_account(db, account_id)
    removed = [src for src, _ in pairs]
    await _record(db, account_id, selected.folder_id, removed, account.modseq)
    lines = _expunge_lines(items, set(removed), selected.qresync)
    code = _copyuid(dest.uidvalidity, removed, [new.uid for _, new in pairs])
    return Result(lines=lines, code=code)


def _when(value: str) -> datetime:
    try:
        return datetime.strptime(value.strip(), DATE_FORMAT)
    except ValueError as error:
        raise ProtocolError(
            "APPEND needs a date and time such as 1-Feb-2026 10:00:00 +0000"
        ) from error


async def append(db: AsyncSession, account_id: UUID, args: list) -> Result:
    """APPEND mailbox [flags] [date] message. The message is the last argument, as a literal."""
    if len(args) < 2:
        raise ProtocolError("APPEND needs a folder and a message")
    mailbox = text(args[0])
    message = args[-1]
    if not isinstance(message, Literal):
        raise ProtocolError("APPEND needs the message as a literal")
    index = 1
    flags: list[str] = []
    when = None
    if index < len(args) - 1 and isinstance(args[index], list):
        flags = [text(token) for token in args[index]]
        index += 1
    if index < len(args) - 1:
        when = _when(text(args[index]))
        index += 1
    if index != len(args) - 1:
        raise ProtocolError("APPEND has an argument that is not known")
    dest = await storage.folder(db, account_id, mailbox)
    item = await storage.append(db, account_id, mailbox, bytes(message), flags, when)
    return Result(code=f"APPENDUID {dest.uidvalidity} {item.uid}")


async def prune_history(db: AsyncSession, now: datetime, days: int) -> int:
    """Remove the removed-UID rows older than `days`. A QRESYNC client that is older resyncs in
    full."""
    result = cast(
        CursorResult[Any],
        await db.execute(
            delete(MailExpunged).where(MailExpunged.created_at < now - timedelta(days=days))
        ),
    )
    await db.flush()
    return int(result.rowcount or 0)
