"""Message commands of IMAP: FETCH, SEARCH and STORE, with their UID forms and CONDSTORE.

A command reads the messages of the selected folder inside its own transaction. The replies are
built before the commit, so no ORM row is used after it ends. Changes to flags go through
`storage.set_flags`, which keeps the modification sequence right.
"""

from dataclasses import replace
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.mailserver import imap_fetch, imap_search, storage
from app.mailserver.imap_mailbox import Selected, uid_set
from app.mailserver.imap_wire import (
    Atom,
    ProtocolError,
    Result,
    in_set,
    parse_set,
    text,
    untagged,
)
from app.mailserver.tables_imap import MailExpunged
from app.mailserver.tables_mail import MailFolder, MailItem

STORE_OPERATIONS = {"FLAGS": "replace", "+FLAGS": "add", "-FLAGS": "remove"}


async def load(db: AsyncSession, selected: Selected) -> tuple[MailFolder, list[MailItem]]:
    """The selected folder and its messages in UID order."""
    row = await db.get(MailFolder, selected.folder_id)
    if row is None:
        raise storage.StorageError("the folder was removed, so select it again")
    return row, await storage.items(db, row)


def pick(items: list[MailItem], spec: str, uid_mode: bool) -> list[tuple[int, MailItem]]:
    """The messages in a set. A set of UIDs is matched on UIDs, otherwise on sequence numbers."""
    largest = items[-1].uid if uid_mode and items else len(items)
    ranges = parse_set(spec, largest)
    out: list[tuple[int, MailItem]] = []
    for seq, item in enumerate(items, start=1):
        value = item.uid if uid_mode else seq
        if in_set(value, ranges):
            out.append((seq, item))
    return out


def _modifiers(tokens: list) -> tuple[int | None, bool]:
    """FETCH modifiers: CHANGEDSINCE n and VANISHED (RFC 7162)."""
    since: int | None = None
    vanished = False
    pos = 0
    while pos < len(tokens):
        name = text(tokens[pos]).upper()
        if name == "CHANGEDSINCE":
            if pos + 1 >= len(tokens):
                raise ProtocolError("CHANGEDSINCE needs a number")
            value = text(tokens[pos + 1])
            if not value.isdigit():
                raise ProtocolError("CHANGEDSINCE needs a number")
            since = int(value)
            pos += 2
        elif name == "VANISHED":
            vanished = True
            pos += 1
        else:
            raise ProtocolError(f"the FETCH modifier {name} is not known")
    return since, vanished


async def fetch(
    db: AsyncSession,
    account_id: UUID,
    selected: Selected,
    args: list,
    uid_mode: bool,
) -> Result:
    if len(args) < 2 or len(args) > 3:
        raise ProtocolError("FETCH needs a set and its attributes")
    spec = text(args[0])
    since: int | None = None
    vanished = False
    if len(args) == 3:
        if not isinstance(args[2], list):
            raise ProtocolError("the FETCH modifiers need a list")
        since, vanished = _modifiers(args[2])
    plan = imap_fetch.plan([args[1]])
    row, items = await load(db, selected)
    lines: list[bytes] = []
    if vanished and since is not None:
        lines.extend(await _vanished_since(db, row, since, spec))
    wanted = pick(items, spec, uid_mode)
    if since is not None:
        wanted = [(seq, item) for seq, item in wanted if item.modseq > since]
    marked: set[int] = set()
    if plan.sets_seen and not selected.read_only and wanted:
        changed, _ = await storage.set_flags(
            db, account_id, [item for _, item in wanted], "add", ["\\Seen"]
        )
        marked = {id(item) for item in changed}
    for seq, item in wanted:
        current = plan
        if id(item) in marked and "FLAGS" not in plan.items:
            current = replace(plan, items=[*plan.items, "FLAGS"])
        view = imap_fetch.View(item)
        data = imap_fetch.items_for(item, current, view, uid_mode, with_modseq=since is not None)
        lines.append(untagged(str(seq).encode("ascii"), b"FETCH " + data))
    return Result(lines=lines)


async def _vanished_since(db: AsyncSession, row: MailFolder, since: int, spec: str) -> list[bytes]:
    """The UIDs in the set that were removed after the client's modseq."""
    ranges = parse_set(spec, 2**53)
    removed = await db.scalars(
        select(MailExpunged.uid).where(
            MailExpunged.folder_id == row.id, MailExpunged.modseq > since
        )
    )
    uids = sorted({uid for uid in removed if in_set(uid, ranges)})
    if not uids:
        return []
    return [untagged(b"VANISHED", uid_set(uids))]


async def search(
    db: AsyncSession,
    selected: Selected,
    args: list,
    uid_mode: bool,
    tag: str,
) -> Result:
    """SEARCH and ESEARCH. With RETURN the reply is ESEARCH, otherwise the older SEARCH line."""
    returns: list[str] | None = None
    if args and isinstance(args[0], Atom) and args[0].upper() == "RETURN":
        if len(args) < 2 or not isinstance(args[1], list):
            raise ProtocolError("RETURN needs a list of options")
        returns = [text(token).upper() for token in args[1]]
        args = args[2:]
        if "SAVE" in returns:
            raise ProtocolError("SEARCH SAVE is not supported by this server")
    _, items = await load(db, selected)
    ctx = imap_search.Context(largest_seq=len(items), largest_uid=items[-1].uid if items else 0)
    tree = imap_search.parse(list(args), ctx, uid_mode)
    matched = imap_search.Matcher(ctx).run(tree, items)
    numbers = [item.uid if uid_mode else seq for seq, item in matched]
    if returns is None:
        return Result(lines=[untagged(b"SEARCH", *[str(n).encode("ascii") for n in numbers])])
    parts: list[bytes] = [b"ESEARCH", b'(TAG "' + tag.encode("ascii") + b'")']
    if uid_mode:
        parts.append(b"UID")
    if "MIN" in returns and numbers:
        parts += [b"MIN", str(min(numbers)).encode("ascii")]
    if "MAX" in returns and numbers:
        parts += [b"MAX", str(max(numbers)).encode("ascii")]
    if "COUNT" in returns:
        parts += [b"COUNT", str(len(numbers)).encode("ascii")]
    if "ALL" in returns and numbers:
        parts += [b"ALL", uid_set(sorted(numbers))]
    return Result(lines=[untagged(*parts)])


def _unchanged(tokens: list) -> int:
    if len(tokens) != 2 or text(tokens[0]).upper() != "UNCHANGEDSINCE":
        raise ProtocolError("STORE modifiers need UNCHANGEDSINCE n")
    value = text(tokens[1])
    if not value.isdigit():
        raise ProtocolError("UNCHANGEDSINCE needs a number")
    return int(value)


def _flags(tokens: list) -> list[str]:
    if len(tokens) == 1 and isinstance(tokens[0], list):
        return [text(token) for token in tokens[0]]
    if any(isinstance(token, list) for token in tokens):
        raise ProtocolError("the flags are not valid")
    return [text(token) for token in tokens]


async def store(
    db: AsyncSession,
    account_id: UUID,
    selected: Selected,
    args: list,
    uid_mode: bool,
) -> Result:
    if selected.read_only:
        raise storage.StorageError("the folder is open read-only")
    if len(args) < 3:
        raise ProtocolError("STORE needs a set, an operation and flags")
    spec = text(args[0])
    index = 1
    unchanged: int | None = None
    if isinstance(args[1], list):
        unchanged = _unchanged(args[1])
        index = 2
    if len(args) < index + 2:
        raise ProtocolError("STORE needs an operation and flags")
    operation_text = text(args[index]).upper()
    silent = operation_text.endswith(".SILENT")
    base = operation_text[: -len(".SILENT")] if silent else operation_text
    operation = STORE_OPERATIONS.get(base)
    if operation is None:
        raise ProtocolError("the STORE operation is not known")
    flags = _flags(args[index + 1 :])
    _, items = await load(db, selected)
    wanted = pick(items, spec, uid_mode)
    changed, modified = await storage.set_flags(
        db, account_id, [item for _, item in wanted], operation, flags, unchanged
    )
    seq_of = {id(item): seq for seq, item in wanted}
    lines: list[bytes] = []
    if not silent or unchanged is not None:
        for item in changed:
            data = imap_fetch.items_for(
                item,
                imap_fetch.Plan(items=["FLAGS"]),
                imap_fetch.View(item),
                uid_mode,
                with_modseq=unchanged is not None,
            )
            lines.append(untagged(str(seq_of[id(item)]).encode("ascii"), b"FETCH " + data))
    code = ""
    if modified:
        numbers = sorted(item.uid if uid_mode else seq_of[id(item)] for item in modified)
        code = "MODIFIED " + uid_set(numbers).decode("ascii")
    return Result(lines=lines, code=code)
