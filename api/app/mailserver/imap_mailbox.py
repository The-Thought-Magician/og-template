"""Mailbox commands of IMAP: LIST, LSUB, STATUS, CREATE, DELETE, RENAME, SUBSCRIBE, SELECT, QUOTA.

Each function takes the caller's session, does its work in that transaction, and returns a
`Result` with the untagged lines. The session writes the lines and then the status.
"""

from dataclasses import dataclass
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.mailserver import storage
from app.mailserver.imap_wire import (
    ProtocolError,
    Result,
    astring,
    flag_list,
    in_set,
    parse_set,
    text,
    untagged,
)
from app.mailserver.tables_imap import MailExpunged
from app.mailserver.tables_mail import MailAccount, MailFolder

PERMANENT_FLAGS = ("\\Answered", "\\Flagged", "\\Deleted", "\\Seen", "\\Draft", "\\*")
SYSTEM_FLAGS = ("\\Answered", "\\Flagged", "\\Deleted", "\\Seen", "\\Draft")
STATUS_ITEMS = ("MESSAGES", "RECENT", "UIDNEXT", "UIDVALIDITY", "UNSEEN", "HIGHESTMODSEQ")
LIST_OPTIONS = ("SUBSCRIBED", "SPECIAL-USE", "RECURSIVEMATCH", "REMOTE")
RETURN_OPTIONS = ("STATUS", "CHILDREN", "SPECIAL-USE", "SUBSCRIBED")
KIB = 1024


@dataclass
class Selected:
    """The folder a client has open. Only ids and numbers, never ORM rows, cross commands."""

    folder_id: UUID
    name: str
    read_only: bool
    uidvalidity: int
    condstore: bool = False
    qresync: bool = False


def word(args: list, index: int) -> str:
    if index >= len(args):
        raise ProtocolError("the command is missing an argument")
    return text(args[index])


MAX_PATTERN = 512


def _pattern(wanted: str, name: str) -> bool:
    """LIST wildcards: `*` matches anything, `%` anything but the hierarchy delimiter.

    The match is a table of pattern against name, so a pattern with many wildcards takes time in
    proportion to its length times the name's, and never backtracks the way a regular expression
    can.
    """
    if name == "INBOX":
        wanted, name = wanted.casefold(), name.casefold()
    return _wild(wanted, name)


def _wild(pattern: str, text: str) -> bool:
    # row[j] says whether the pattern read so far matches the first j characters of the name.
    row = [True] + [False] * len(text)
    for ch in pattern:
        new = [False] * (len(text) + 1)
        new[0] = row[0] if ch in "*%" else False
        for j in range(1, len(text) + 1):
            if ch == "*":
                new[j] = row[j] or new[j - 1]
            elif ch == "%":
                new[j] = row[j] or (new[j - 1] and text[j - 1] != "/")
            else:
                new[j] = row[j - 1] and text[j - 1] == ch
        row = new
    return row[-1]


def _attributes(row: MailFolder) -> bytes:
    parts = ["\\HasNoChildren"]
    if row.special_use:
        parts.append(row.special_use)
    return flag_list(parts)


def _status_values(counts: dict[str, int], items: list[str]) -> bytes:
    values = {
        "MESSAGES": counts["messages"],
        "RECENT": 0,
        "UIDNEXT": counts["uidnext"],
        "UIDVALIDITY": counts["uidvalidity"],
        "UNSEEN": counts["unseen"],
        "HIGHESTMODSEQ": counts["highestmodseq"],
    }
    pairs = [f"{item} {values[item]}".encode("ascii") for item in items]
    return b"(" + b" ".join(pairs) + b")"


def _status_items(value: object) -> list[str]:
    if not isinstance(value, list) or not value:
        raise ProtocolError("STATUS needs a list of items")
    if not all(isinstance(item, str) for item in value):
        raise ProtocolError("the STATUS items must be names")
    names = [str(item).upper() for item in value]
    for name in names:
        if name not in STATUS_ITEMS:
            raise ProtocolError(f"the STATUS item {name} is not known")
    return names


async def list_folders(db: AsyncSession, account: MailAccount, args: list, lsub: bool) -> Result:
    """LIST and LSUB, with the LIST-EXTENDED selection and RETURN options."""
    options: set[str] = set()
    index = 0
    if args and isinstance(args[0], list):
        options = {str(item).upper() for item in args[0] if isinstance(item, str)}
        index = 1
    for option in options:
        if option not in LIST_OPTIONS:
            raise ProtocolError(f"the LIST option {option} is not known")
    reference = word(args, index)
    pattern = word(args, index + 1)
    returns: list[str] = []
    status_items: list[str] = list(STATUS_ITEMS)
    rest = args[index + 2 :]
    if rest:
        if len(rest) != 2 or not isinstance(rest[0], str) or rest[0].upper() != "RETURN":
            raise ProtocolError("LIST has an option that is not known")
        if not isinstance(rest[1], list):
            raise ProtocolError("RETURN needs a list")
        tokens = rest[1]
        pos = 0
        while pos < len(tokens):
            name = str(tokens[pos]).upper() if isinstance(tokens[pos], str) else ""
            if name not in RETURN_OPTIONS:
                raise ProtocolError(f"the RETURN option {name} is not known")
            returns.append(name)
            if name == "STATUS":
                if pos + 1 >= len(tokens) or not isinstance(tokens[pos + 1], list):
                    raise ProtocolError("RETURN STATUS needs a list of items")
                status_items = _status_items(tokens[pos + 1])
                pos += 1
            pos += 1
    wanted = reference + pattern
    if len(wanted) > MAX_PATTERN:
        raise ProtocolError("the LIST pattern is too long")
    result = Result()
    if wanted == "" and not lsub:
        result.lines.append(untagged(b"LIST", flag_list(["\\Noselect"]), b'"/"', b'""'))
        return result
    rows = await _folders(db, account.id, subscribed_only="SUBSCRIBED" in options or lsub)
    for row in rows:
        if not _pattern(wanted, row.name):
            continue
        label = b"LSUB" if lsub else b"LIST"
        attrs = (
            _attributes(row)
            if not lsub
            else flag_list([row.special_use] if row.special_use else [])
        )
        result.lines.append(untagged(label, attrs, b'"/"', astring(row.name)))
        if "STATUS" in returns:
            counts = await storage.counts(db, row)
            values = _status_values(counts, status_items)
            result.lines.append(untagged(b"STATUS", astring(row.name), values))
    return result


async def _folders(db: AsyncSession, account_id: UUID, subscribed_only: bool) -> list[MailFolder]:
    query = select(MailFolder).where(MailFolder.account_id == account_id)
    if subscribed_only:
        query = query.where(MailFolder.subscribed.is_(True))
    return list(await db.scalars(query.order_by(MailFolder.name)))


async def status(db: AsyncSession, account: MailAccount, args: list) -> Result:
    name = word(args, 0)
    if len(args) < 2 or not isinstance(args[1], list):
        raise ProtocolError("STATUS needs a list of items")
    items = _status_items(args[1])
    row = await storage.folder(db, account.id, name)
    counts = await storage.counts(db, row)
    return Result(lines=[untagged(b"STATUS", astring(row.name), _status_values(counts, items))])


def _clean_name(name: str) -> str:
    return storage.check_folder_name(name)


async def create(db: AsyncSession, account: MailAccount, args: list) -> Result:
    name = word(args, 0)
    if len(args) > 1:
        raise storage.StorageError("special-use folders are set by the server, not by CREATE here")
    await storage.create_folder(db, account.id, name)
    return Result()


async def delete(
    db: AsyncSession, account: MailAccount, args: list, selected: Selected | None
) -> Result:
    name = word(args, 0)
    if selected is not None and storage.folder_name(name) == selected.name:
        raise storage.StorageError("close the folder before deleting it")
    await storage.delete_folder(db, account.id, name)
    return Result()


async def rename(db: AsyncSession, account: MailAccount, args: list) -> Result:
    old = word(args, 0)
    new = word(args, 1)
    row = await storage.folder(db, account.id, old)
    if row.name == "INBOX":
        # RFC 9051: INBOX stays, and its messages move to the new folder.
        target = await storage.create_folder(db, account.id, new)
        messages = await storage.items(db, row)
        if messages:
            pairs = await storage.move(db, account.id, messages, target.name)
            # The messages leave INBOX, so QRESYNC and IDLE clients must hear of them as removed.
            modseq = (await storage.lock_account(db, account.id)).modseq
            for source, _ in pairs:
                db.add(
                    MailExpunged(account_id=account.id, folder_id=row.id, uid=source, modseq=modseq)
                )
            await db.flush()
        return Result()
    if row.special_use is not None:
        raise storage.StorageError("this folder cannot be renamed")
    clean = _clean_name(new)
    taken = await db.scalar(
        select(MailFolder.id).where(MailFolder.account_id == account.id, MailFolder.name == clean)
    )
    if taken is not None:
        raise storage.StorageError("a folder with that name already exists")
    row.name = clean
    await db.flush()
    return Result()


async def subscribe(db: AsyncSession, account: MailAccount, args: list, value: bool) -> Result:
    row = await storage.folder(db, account.id, word(args, 0))
    row.subscribed = value
    await db.flush()
    return Result()


async def select_folder(
    db: AsyncSession,
    account: MailAccount,
    args: list,
    read_only: bool,
    enabled: set[str],
) -> Result:
    """SELECT and EXAMINE. With QRESYNC, the UIDs removed since the client's state are sent."""
    name = word(args, 0)
    condstore = False
    resync: list | None = None
    if len(args) > 1:
        if not isinstance(args[1], list):
            raise ProtocolError("SELECT options need a list")
        for item in args[1]:
            option = str(item).upper() if isinstance(item, str) else ""
            if option == "CONDSTORE":
                condstore = True
            elif option == "QRESYNC":
                resync = []
            elif resync is not None and isinstance(item, list):
                resync = list(item)
            else:
                raise ProtocolError(f"the SELECT option {option} is not known")
    if resync is not None and "QRESYNC" not in enabled:
        raise ProtocolError("ENABLE QRESYNC first")
    row = await storage.folder(db, account.id, name)
    counts = await storage.counts(db, row)
    selected = Selected(
        folder_id=row.id,
        name=row.name,
        read_only=read_only,
        uidvalidity=row.uidvalidity,
        condstore=condstore or resync is not None,
        qresync=resync is not None,
    )
    result = Result(selected=selected)
    result.lines.append(untagged(b"FLAGS", flag_list(list(SYSTEM_FLAGS))))
    result.lines.append(untagged(str(counts["messages"]).encode("ascii"), b"EXISTS"))
    result.lines.append(untagged(b"OK [UIDVALIDITY %d] UIDs valid" % row.uidvalidity))
    result.lines.append(untagged(b"OK [UIDNEXT %d] Predicted next UID" % counts["uidnext"]))
    result.lines.append(untagged(b"OK [HIGHESTMODSEQ %d] Highest" % counts["highestmodseq"]))
    if not read_only:
        flags = flag_list(list(PERMANENT_FLAGS))
        result.lines.append(untagged(b"OK [PERMANENTFLAGS " + flags + b"] Flags permitted"))
    if resync is not None:
        result.lines.extend(await _resync(db, row, resync))
    result.code = "READ-ONLY" if read_only else "READ-WRITE"
    return result


async def _resync(db: AsyncSession, row: MailFolder, resync: list) -> list[bytes]:
    """QRESYNC data: the removed UIDs since the client's modseq, then the changed messages."""
    if len(resync) < 2:
        raise ProtocolError("QRESYNC needs the UIDVALIDITY and the modseq")
    if not str(resync[0]).isdigit() or not str(resync[1]).isdigit():
        raise ProtocolError("QRESYNC needs numbers")
    known = None
    if len(resync) >= 3 and isinstance(resync[2], str):
        known = parse_set(str(resync[2]), 2**53)
    if int(resync[0]) != row.uidvalidity:
        return []
    since = int(resync[1])
    lines: list[bytes] = []
    removed = await db.scalars(
        select(MailExpunged.uid).where(
            MailExpunged.folder_id == row.id, MailExpunged.modseq > since
        )
    )
    uids = sorted({uid for uid in removed if known is None or in_set(uid, known)})
    if uids:
        lines.append(untagged(b"VANISHED (EARLIER)", uid_set(uids)))
    messages = await storage.index_rows(db, row)
    for seq, item in enumerate(messages, start=1):
        if item.modseq > since:
            lines.append(
                untagged(
                    str(seq).encode("ascii"),
                    b"FETCH (UID %d FLAGS %s MODSEQ (%d))"
                    % (item.uid, flag_list(item.flags), item.modseq),
                )
            )
    return lines


def uid_set(uids: list[int]) -> bytes:
    """A sorted list of numbers as ranges, such as 1:3,5."""
    ranges: list[str] = []
    if not uids:
        return b""
    start = prev = uids[0]
    for uid in uids[1:]:
        if uid == prev + 1:
            prev = uid
        else:
            ranges.append(_range(start, prev))
            start = prev = uid
    ranges.append(_range(start, prev))
    return ",".join(ranges).encode("ascii")


def _range(start: int, end: int) -> str:
    return str(start) if start == end else f"{start}:{end}"


async def getquota(db: AsyncSession, account: MailAccount, root: str) -> Result:
    """GETQUOTA: the one root is the account's own storage, named "" (RFC 9208)."""
    if root != "":
        raise storage.StorageError("there is no quota root with that name")
    return Result(lines=[_quota_line(account)])


async def getquotaroot(db: AsyncSession, account: MailAccount, name: str) -> Result:
    row = await storage.folder(db, account.id, name)
    return Result(lines=[untagged(b"QUOTAROOT", astring(row.name), b'""'), _quota_line(account)])


def _quota_line(account: MailAccount) -> bytes:
    used = -(-max(account.used_bytes, 0) // KIB)
    limit = -(-account.quota_bytes // KIB)
    return untagged(b'QUOTA ""', b"(STORAGE %d %d)" % (used, limit))
