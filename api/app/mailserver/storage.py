"""Folders and messages in the database. Both the SMTP half and the IMAP half use these calls.

Each function takes the caller's session and does not commit. The caller runs one transaction per
client command, so a failure leaves nothing half done. A change to messages first locks the
account row. That gives each new UID and each new modification sequence number to one writer at
a time, and keeps the quota sum right under parallel writes. Errors are `StorageError`, and their
text is a plain sentence that the client may show.
"""

import re
import time
from dataclasses import dataclass
from datetime import UTC, datetime
from uuid import UUID

from sqlalchemy import Select, func, not_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.mailserver.tables_mail import MailAccount, MailFolder, MailItem

DEFAULT_FOLDERS = (
    ("INBOX", None),
    ("Sent", "\\Sent"),
    ("Drafts", "\\Drafts"),
    ("Trash", "\\Trash"),
    ("Junk", "\\Junk"),
    ("Archive", "\\Archive"),
)
SYSTEM_FLAGS = ("\\Seen", "\\Answered", "\\Flagged", "\\Deleted", "\\Draft")
KEYWORD = re.compile(r"[A-Za-z0-9$_.\-]{1,64}")
MAX_FOLDER_NAME = 255
# These would break the quoted names in IMAP replies, or the folder paths of other clients.
FOLDER_FORBIDDEN = frozenset('"\\/')


class StorageError(Exception):
    """The action is refused. The text is safe to show to the client."""


def clean_flags(flags: list[str] | tuple[str, ...], allow_recent: bool = False) -> list[str]:
    """Check flags from a client. Only the system flags and plain keywords are kept."""
    out: list[str] = []
    for flag in flags:
        if flag.startswith("\\"):
            if flag == "\\Recent" and allow_recent:
                pass
            elif flag not in SYSTEM_FLAGS:
                raise StorageError(f"the flag {flag} is not known")
        elif not KEYWORD.fullmatch(flag):
            raise StorageError("a keyword flag has characters that are not allowed")
        if flag not in out:
            out.append(flag)
    return sorted(out)


def _now() -> datetime:
    return datetime.now(UTC)


async def lock_account(session: AsyncSession, account_id: UUID) -> MailAccount:
    """The account row, locked until the transaction ends."""
    account = await session.scalar(
        select(MailAccount).where(MailAccount.id == account_id).with_for_update()
    )
    if account is None:
        raise StorageError("the mailbox does not exist")
    return account


async def ensure_folders(session: AsyncSession, account: MailAccount) -> list[MailFolder]:
    """Make the default folders that are missing. Each new folder gets its own UIDVALIDITY."""
    existing = set(
        await session.scalars(select(MailFolder.name).where(MailFolder.account_id == account.id))
    )
    for name, special in DEFAULT_FOLDERS:
        if name not in existing:
            session.add(
                MailFolder(
                    account_id=account.id,
                    name=name,
                    special_use=special,
                    uidvalidity=int(time.time() * 1000) + len(existing),
                )
            )
            existing.add(name)
    await session.flush()
    return list(
        await session.scalars(select(MailFolder).where(MailFolder.account_id == account.id))
    )


def check_folder_name(name: str) -> str:
    """The folder name with its spaces cut, or StorageError. INBOX and control characters are
    refused.

    A name from a literal can hold a line break, which would let the client write reply lines.
    """
    clean = name.strip()
    if not clean or len(clean) > MAX_FOLDER_NAME or folder_name(clean) == "INBOX":
        raise StorageError("that folder name is not allowed")
    if any(ch in FOLDER_FORBIDDEN or ord(ch) < 0x20 or ord(ch) == 0x7F for ch in clean):
        raise StorageError("that folder name has a character that is not allowed")
    return clean


@dataclass(frozen=True)
class IndexRow:
    """The three things a client needs to know about a message, without its bytes."""

    uid: int
    modseq: int
    flags: list[str]


def index_query(folder_id: UUID) -> Select:
    """The UID, modification sequence and flags of a folder in UID order. It never reads the
    bytes."""
    return (
        select(MailItem.uid, MailItem.modseq, MailItem.flags)
        .where(MailItem.folder_id == folder_id)
        .order_by(MailItem.uid)
    )


async def index_rows(session: AsyncSession, folder_row: MailFolder) -> list[IndexRow]:
    """The index of a folder. Use it where the bytes are not needed, as IDLE and QRESYNC do."""
    rows = await session.execute(index_query(folder_row.id))
    return [IndexRow(int(uid), int(modseq), list(flags or [])) for uid, modseq, flags in rows]


def folder_name(name: str) -> str:
    """INBOX is not case sensitive. Other folder names are kept as the client sent them."""
    if name.upper() == "INBOX":
        return "INBOX"
    return name


async def folder(session: AsyncSession, account_id: UUID, name: str) -> MailFolder:
    row = await session.scalar(
        select(MailFolder).where(
            MailFolder.account_id == account_id, MailFolder.name == folder_name(name)
        )
    )
    if row is None:
        raise StorageError("there is no folder with that name")
    return row


async def create_folder(session: AsyncSession, account_id: UUID, name: str) -> MailFolder:
    """Make a folder. The name is checked by check_folder_name before anything is written."""
    clean = check_folder_name(name)
    exists = await session.scalar(
        select(MailFolder.id).where(MailFolder.account_id == account_id, MailFolder.name == clean)
    )
    if exists is not None:
        raise StorageError("a folder with that name already exists")
    row = MailFolder(
        account_id=account_id, name=clean, special_use=None, uidvalidity=int(time.time() * 1000)
    )
    session.add(row)
    await session.flush()
    return row


async def delete_folder(session: AsyncSession, account_id: UUID, name: str) -> None:
    """Remove a folder and its messages. INBOX and the default folders cannot be removed."""
    row = await folder(session, account_id, name)
    if row.name == "INBOX" or row.special_use is not None:
        raise StorageError("this folder cannot be deleted")
    account = await lock_account(session, account_id)
    size = await session.scalar(
        select(func.coalesce(func.sum(MailItem.size), 0)).where(MailItem.folder_id == row.id)
    )
    account.used_bytes -= int(size or 0)
    await session.delete(row)
    await session.flush()


async def append(
    session: AsyncSession,
    account_id: UUID,
    folder_text: str,
    raw: bytes,
    flags: list[str] | tuple[str, ...] = (),
    internal_date: datetime | None = None,
) -> MailItem:
    """Store one message at the end of a folder and give it the next UID and modseq."""
    account = await lock_account(session, account_id)
    size = len(raw)
    if account.used_bytes + size > account.quota_bytes:
        raise StorageError("the mailbox is full")
    target = await folder(session, account_id, folder_text)
    uid = account.next_uid
    account.next_uid += 1
    account.modseq += 1
    account.used_bytes += size
    item = MailItem(
        account_id=account_id,
        folder_id=target.id,
        uid=uid,
        modseq=account.modseq,
        flags=clean_flags(flags),
        internal_date=internal_date or _now(),
        size=size,
        raw=raw,
    )
    session.add(item)
    await session.flush()
    return item


async def items(
    session: AsyncSession,
    folder_row: MailFolder,
    first_uid: int = 1,
    last_uid: int | None = None,
    after_modseq: int | None = None,
) -> list[MailItem]:
    """The messages of a folder in UID order. last_uid None means no upper limit."""
    query = select(MailItem).where(MailItem.folder_id == folder_row.id, MailItem.uid >= first_uid)
    if last_uid is not None:
        query = query.where(MailItem.uid <= last_uid)
    if after_modseq is not None:
        query = query.where(MailItem.modseq > after_modseq)
    return list(await session.scalars(query.order_by(MailItem.uid)))


async def counts(session: AsyncSession, folder_row: MailFolder) -> dict[str, int]:
    """The numbers that STATUS reports: messages, unseen, and the next UID of the account."""
    account = await session.get(MailAccount, folder_row.account_id)
    if account is None:
        raise StorageError("the mailbox does not exist")
    total, unseen = (
        await session.execute(
            select(
                func.count(MailItem.id),
                func.count(MailItem.id).filter(not_(MailItem.flags.contains(["\\Seen"]))),
            ).where(MailItem.folder_id == folder_row.id)
        )
    ).one()
    return {
        "messages": int(total),
        "unseen": int(unseen),
        "uidnext": account.next_uid,
        "uidvalidity": folder_row.uidvalidity,
        "highestmodseq": account.modseq,
    }


async def set_flags(
    session: AsyncSession,
    account_id: UUID,
    messages: list[MailItem],
    operation: str,
    flags: list[str] | tuple[str, ...],
    unchanged_since: int | None = None,
) -> tuple[list[MailItem], list[MailItem]]:
    """Change flags with operation replace, add or remove. Returns (changed, modified_since).

    A message whose modseq is above unchanged_since is not changed and is returned in the second
    list, as CONDSTORE asks.
    """
    if operation not in ("replace", "add", "remove"):
        raise StorageError("the flag operation is not known")
    wanted = set(clean_flags(flags))
    account = await lock_account(session, account_id)
    changed: list[MailItem] = []
    modified: list[MailItem] = []
    for item in messages:
        if item.account_id != account_id:
            raise StorageError("that message is not in this mailbox")
        if unchanged_since is not None and item.modseq > unchanged_since:
            modified.append(item)
            continue
        current = set(item.flags)
        if operation == "replace":
            new = set(wanted)
        elif operation == "add":
            new = current | wanted
        else:
            new = current - wanted
        if new != current:
            account.modseq += 1
            item.modseq = account.modseq
            item.flags = sorted(new)
            changed.append(item)
    await session.flush()
    return changed, modified


async def expunge(session: AsyncSession, account_id: UUID, messages: list[MailItem]) -> list[int]:
    """Remove messages for good. Returns their UIDs in order."""
    account = await lock_account(session, account_id)
    uids: list[int] = []
    for item in messages:
        if item.account_id != account_id:
            raise StorageError("that message is not in this mailbox")
        account.used_bytes -= item.size
        uids.append(item.uid)
        await session.delete(item)
    if uids:
        account.modseq += 1
    await session.flush()
    return sorted(uids)


async def copy(
    session: AsyncSession, account_id: UUID, messages: list[MailItem], folder_text: str
) -> list[tuple[int, MailItem]]:
    """Copy messages to another folder. Returns (UID in the source, new item) pairs."""
    account = await lock_account(session, account_id)
    target = await folder(session, account_id, folder_text)
    size = sum(item.size for item in messages)
    if account.used_bytes + size > account.quota_bytes:
        raise StorageError("the mailbox is full")
    return await _copy_rows(session, account, target, messages)


async def _copy_rows(
    session: AsyncSession, account: MailAccount, target: MailFolder, messages: list[MailItem]
) -> list[tuple[int, MailItem]]:
    pairs: list[tuple[int, MailItem]] = []
    for item in messages:
        if item.account_id != account.id:
            raise StorageError("that message is not in this mailbox")
        account.modseq += 1
        account.used_bytes += item.size
        new = MailItem(
            account_id=account.id,
            folder_id=target.id,
            uid=account.next_uid,
            modseq=account.modseq,
            flags=list(item.flags),
            internal_date=item.internal_date,
            size=item.size,
            raw=item.raw,
        )
        account.next_uid += 1
        session.add(new)
        pairs.append((item.uid, new))
    await session.flush()
    return pairs


async def move(
    session: AsyncSession, account_id: UUID, messages: list[MailItem], folder_text: str
) -> list[tuple[int, MailItem]]:
    """Move messages: copy them, then remove the sources. Returns the same pairs as copy.

    A move does not grow the mailbox, so the quota is not checked: a full mailbox can still move.
    """
    account = await lock_account(session, account_id)
    target = await folder(session, account_id, folder_text)
    pairs = await _copy_rows(session, account, target, messages)
    for item in messages:
        account.used_bytes -= item.size
        await session.delete(item)
    account.modseq += 1
    await session.flush()
    return pairs
