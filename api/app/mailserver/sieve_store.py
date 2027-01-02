"""Sieve scripts of an account in the database: list, read, write, delete, rename and activate.

Each function takes the caller's session and does not commit. A script is checked with the same
parser that runs it, so a script that is kept is always one that can run. Names are letters,
digits, dot, dash and underscore, at most 128 characters (a narrower rule than RFC 5804 allows).
At most one script per account is active, and delivery runs only that one.
"""

import re
from datetime import UTC, datetime
from uuid import UUID

from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.mailserver.sieve_parse import SieveError, parse
from app.mailserver.tables_imap import MailSieveScript

NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,127}")


class ScriptError(Exception):
    """A script action is refused. `code` is the ManageSieve response code, such as NONEXISTENT."""

    def __init__(self, text: str, code: str = "") -> None:
        super().__init__(text)
        self.code = code


def check_name(name: str) -> None:
    if NAME.fullmatch(name) is None:
        raise ScriptError("the script name may use letters, digits, dot, dash and underscore only")


def check_size(body: str, max_bytes: int) -> None:
    if len(body.encode("utf-8")) > max_bytes:
        raise ScriptError("the script is larger than this server keeps", "QUOTA/MAXSIZE")


def check_text(body: str, max_bytes: int) -> None:
    """Refuse a script that is too large or that this server cannot run. Plain sentences only."""
    check_size(body, max_bytes)
    try:
        parse(body)
    except SieveError as error:
        raise ScriptError(str(error)) from error


async def list_scripts(db: AsyncSession, account_id: UUID) -> list[tuple[str, bool]]:
    rows = await db.scalars(
        select(MailSieveScript)
        .where(MailSieveScript.account_id == account_id)
        .order_by(MailSieveScript.name)
    )
    return [(row.name, bool(row.active)) for row in rows]


async def _row(db: AsyncSession, account_id: UUID, name: str) -> MailSieveScript | None:
    return await db.scalar(
        select(MailSieveScript).where(
            MailSieveScript.account_id == account_id, MailSieveScript.name == name
        )
    )


async def get_script(db: AsyncSession, account_id: UUID, name: str) -> str:
    row = await _row(db, account_id, name)
    if row is None:
        raise ScriptError("there is no script with that name", "NONEXISTENT")
    return row.body


async def put_script(
    db: AsyncSession, account_id: UUID, name: str, body: str, max_bytes: int
) -> None:
    """Keep a script under a name, replacing the old text. A script that does not parse is
    refused."""
    check_name(name)
    check_text(body, max_bytes)
    row = await _row(db, account_id, name)
    if row is None:
        db.add(MailSieveScript(account_id=account_id, name=name, body=body))
    else:
        row.body = body
        row.updated_at = datetime.now(UTC)
    await db.flush()


async def delete_script(db: AsyncSession, account_id: UUID, name: str) -> None:
    row = await _row(db, account_id, name)
    if row is None:
        raise ScriptError("there is no script with that name", "NONEXISTENT")
    if row.active:
        raise ScriptError("the active script cannot be deleted", "ACTIVE")
    await db.delete(row)
    await db.flush()


async def rename_script(db: AsyncSession, account_id: UUID, old: str, new: str) -> None:
    check_name(new)
    row = await _row(db, account_id, old)
    if row is None:
        raise ScriptError("there is no script with that name", "NONEXISTENT")
    if await _row(db, account_id, new) is not None:
        raise ScriptError("a script with the new name already exists", "ALREADYEXISTS")
    row.name = new
    await db.flush()


async def set_active(db: AsyncSession, account_id: UUID, name: str) -> None:
    """Make one script active. An empty name makes no script active, as RFC 5804 allows."""
    await db.execute(
        update(MailSieveScript).where(MailSieveScript.account_id == account_id).values(active=False)
    )
    if name == "":
        await db.flush()
        return
    row = await _row(db, account_id, name)
    if row is None:
        raise ScriptError("there is no script with that name", "NONEXISTENT")
    row.active = True
    await db.flush()


async def active_body(db: AsyncSession, account_id: UUID) -> str | None:
    """The text of the active script, for delivery. None when no script is active."""
    return await db.scalar(
        select(MailSieveScript.body).where(
            MailSieveScript.account_id == account_id, MailSieveScript.active.is_(True)
        )
    )
