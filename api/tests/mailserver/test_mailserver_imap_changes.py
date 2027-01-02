"""APPEND, COPY, MOVE, EXPUNGE and CLOSE through a real IMAP conversation on the test database,
and the pruning of the removal history.

Each test makes its own account, so the tests do not depend on each other. The connection reads
from a fed stream and writes to a fake socket, so no network port is opened.
"""

import asyncio
import re
import secrets
from datetime import UTC, datetime, timedelta
from uuid import UUID

from fastapi import FastAPI
from sqlalchemy import select

from app.mailserver import accounts, imap_changes, storage
from app.mailserver.imap_session import Connection, Shared
from app.mailserver.settings_imap import ImapSettings
from app.mailserver.settings_mail import MailserverSettings
from app.mailserver.tables_imap import MailExpunged
from tests.mailserver.fakes import FakeWriter, as_writer

PASSWORD = "correct horse battery"
MESSAGE = b"Subject: hi\r\n\r\nbody\r\n"


async def _account(app: FastAPI) -> tuple[str, UUID]:
    domain = f"{secrets.token_hex(4)}.example"
    settings = MailserverSettings(_env_file=None, hostname="mail.example.com")  # pyright: ignore[reportCallIssue]
    async with app.state.sessions() as session:
        await accounts.add_domain(session, domain)
        account = await accounts.create_account(session, f"ann@{domain}", PASSWORD, settings)
        await session.commit()
        return f"ann@{domain}", account.id


def _shared(app: FastAPI) -> Shared:
    return Shared(
        sessions=app.state.sessions,
        mail=MailserverSettings(_env_file=None),  # pyright: ignore[reportCallIssue]
        imap=ImapSettings(_env_file=None, imap_plain_login=True),  # pyright: ignore[reportCallIssue]
        tls_context=None,
    )


async def _talk(app: FastAPI, user: str, *commands: bytes) -> bytes:
    """Sign in, send the commands in order, log out, and return what the server wrote."""
    wire = b'a0 LOGIN %s "%s"\r\n' % (user.encode(), PASSWORD.encode()) + b"".join(commands)
    reader = asyncio.StreamReader()
    reader.feed_data(wire + b"zz LOGOUT\r\n")
    reader.feed_eof()
    writer = FakeWriter()
    await Connection(_shared(app), reader, as_writer(writer)).run()
    return writer.out


def _append(tag: str, folder: str, flags: str = "", when: str = "") -> bytes:
    head = f"{tag} APPEND {folder} {flags}{when}{{{len(MESSAGE)}}}\r\n"
    return head.encode() + MESSAGE + b"\r\n"


async def test_append_keeps_the_flags_and_the_given_date(app: FastAPI) -> None:
    user, _ = await _account(app)
    out = await _talk(
        app,
        user,
        _append("a1", "INBOX", flags="(\\Seen) ", when='"1-Feb-2026 10:00:00 +0000" '),
        b"a2 SELECT INBOX\r\n",
        b"a3 FETCH 1 (FLAGS INTERNALDATE)\r\n",
    )
    assert re.search(rb"a1 OK \[APPENDUID \d+ 1\]", out)
    assert b'* 1 FETCH (FLAGS (\\Seen) INTERNALDATE " 1-Feb-2026 10:00:00 +0000")' in out


async def test_append_refuses_a_bad_date_or_a_message_that_is_not_a_literal(app: FastAPI) -> None:
    user, _ = await _account(app)
    out = await _talk(
        app,
        user,
        b"a1 APPEND INBOX\r\n",
        b'a2 APPEND INBOX "soon" {%d}\r\n' % len(MESSAGE) + MESSAGE + b"\r\n",
        b'a3 APPEND INBOX "hello"\r\n',
        b'a4 APPEND INBOX "1-Feb-2026 10:00:00 +0000" extra {%d}\r\n' % len(MESSAGE)
        + MESSAGE
        + b"\r\n",
        b"a5 STATUS INBOX (MESSAGES)\r\n",
    )
    for tag in (b"a1", b"a2", b"a3", b"a4"):
        assert b"%s BAD" % tag in out
    assert b"MESSAGES 0" in out


async def test_copy_reports_the_new_uids_and_an_empty_set_copies_nothing(app: FastAPI) -> None:
    user, _ = await _account(app)
    out = await _talk(
        app,
        user,
        _append("a2", "INBOX"),
        _append("a3", "INBOX"),
        b"a4 SELECT INBOX\r\n",
        b"a5 COPY 1:2 Archive\r\n",
        b"a6 COPY 9 Archive\r\n",
        b"a7 COPY 1 Nowhere\r\n",
        b"a8 COPY 1\r\n",
    )
    assert re.search(rb"a5 OK \[COPYUID \d+ 1:2 3:4\]", out)
    assert out.count(b"COPYUID") == 1
    assert b"a6 OK" in out
    assert b"a7 NO" in out
    assert b"a8 BAD" in out


async def test_move_expunges_the_source_and_refuses_read_only_or_same_folder(app: FastAPI) -> None:
    user, _ = await _account(app)
    out = await _talk(
        app,
        user,
        _append("a2", "INBOX"),
        _append("a3", "INBOX"),
        b"a4 SELECT INBOX\r\n",
        b"a5 MOVE 2 Archive\r\n",
        b"a6 EXAMINE INBOX\r\n",
        b"a7 MOVE 1 Archive\r\n",
        b"a8 SELECT INBOX\r\n",
        b"a9 MOVE 1 INBOX\r\n",
        b"b1 MOVE 1\r\n",
        b"b2 MOVE 9 Archive\r\n",
    )
    assert b"* 2 EXPUNGE" in out
    assert re.search(rb"a5 OK \[COPYUID \d+ 2 3\]", out)
    assert out.count(b"COPYUID") == 1
    assert b"a7 NO" in out and b"read-only" in out
    assert b"a9 NO" in out and b"another folder" in out
    assert b"b1 BAD" in out
    assert b"b2 OK" in out


async def test_with_qresync_removals_are_sent_as_vanished(app: FastAPI) -> None:
    user, account_id = await _account(app)
    async with app.state.sessions() as session:
        uidvalidity = (await storage.folder(session, account_id, "INBOX")).uidvalidity
    out = await _talk(
        app,
        user,
        _append("a2", "INBOX"),
        _append("a3", "INBOX"),
        _append("a4", "INBOX"),
        b"a5 ENABLE QRESYNC\r\n",
        b"a6 SELECT INBOX (QRESYNC (%d 0))\r\n" % uidvalidity,
        b"a7 STORE 1,3 +FLAGS (\\Deleted)\r\n",
        b"a8 EXPUNGE\r\n",
        b"a9 MOVE 1 Archive\r\n",
    )
    assert b"* VANISHED 1,3" in out
    assert b"* VANISHED 2" in out
    assert b"* 1 EXPUNGE" not in out


async def test_expunge_numbers_each_removal_as_it_goes(app: FastAPI) -> None:
    user, _ = await _account(app)
    out = await _talk(
        app,
        user,
        _append("a1", "INBOX"),
        _append("a2", "INBOX"),
        _append("a3", "INBOX"),
        b"a4 SELECT INBOX\r\n",
        b"a5 STORE 1,3 +FLAGS (\\Deleted)\r\n",
        b"a6 EXPUNGE\r\n",
        b"a7 FETCH 1:* (UID)\r\n",
    )
    assert out.index(b"* 1 EXPUNGE") < out.index(b"* 2 EXPUNGE")
    assert b"* 1 FETCH (UID 2)" in out
    assert b"a6 OK" in out


async def test_expunge_with_nothing_marked_answers_with_no_lines(app: FastAPI) -> None:
    user, _ = await _account(app)
    out = await _talk(
        app,
        user,
        _append("a1", "INBOX"),
        b"a2 SELECT INBOX\r\n",
        b"a3 EXPUNGE\r\n",
    )
    assert b"SELECT completed\r\na3 OK" in out


async def test_uid_expunge_removes_only_the_uids_it_names(app: FastAPI) -> None:
    user, _ = await _account(app)
    out = await _talk(
        app,
        user,
        _append("a1", "INBOX"),
        _append("a2", "INBOX"),
        _append("a3", "INBOX"),
        b"a4 SELECT INBOX\r\n",
        b"a5 STORE 1:2 +FLAGS (\\Deleted)\r\n",
        b"a6 UID EXPUNGE 2\r\n",
        b"a7 FETCH 1:* (UID)\r\n",
    )
    assert b"* 2 EXPUNGE" in out
    assert b"* 1 EXPUNGE" not in out
    assert b"* 1 FETCH (UID 1)" in out
    assert b"* 2 FETCH (UID 3)" in out


async def test_expunge_on_a_read_only_folder_is_refused(app: FastAPI) -> None:
    user, _ = await _account(app)
    out = await _talk(
        app,
        user,
        _append("a1", "INBOX"),
        b"a2 EXAMINE INBOX\r\n",
        b"a3 EXPUNGE\r\n",
    )
    assert b"a3 NO" in out
    assert b"read-only" in out


async def test_close_removes_deleted_messages_silently_but_not_when_read_only(app: FastAPI) -> None:
    user, _ = await _account(app)
    out = await _talk(
        app,
        user,
        _append("a1", "INBOX"),
        _append("a2", "INBOX"),
        b"a3 SELECT INBOX\r\n",
        b"a4 STORE 1 +FLAGS (\\Deleted)\r\n",
        b"a5 CLOSE\r\n",
        b"a6 STATUS INBOX (MESSAGES)\r\n",
    )
    assert b"a5 OK" in out
    assert b"EXPUNGE" not in out
    assert b"MESSAGES 1" in out

    kept = await _talk(
        app,
        user,
        b"b1 SELECT INBOX\r\n",
        b"b2 STORE 1 +FLAGS (\\Deleted)\r\n",
        b"b3 EXAMINE INBOX\r\n",
        b"b4 CLOSE\r\n",
        b"b5 STATUS INBOX (MESSAGES)\r\n",
    )
    assert b"b4 OK" in kept
    assert b"MESSAGES 1" in kept


async def test_old_removal_records_are_pruned_and_new_ones_kept(app: FastAPI) -> None:
    user, account_id = await _account(app)
    await _talk(
        app,
        user,
        _append("a1", "INBOX"),
        b"a2 SELECT INBOX\r\n",
        b"a3 STORE 1 +FLAGS (\\Deleted)\r\n",
        b"a4 EXPUNGE\r\n",
    )
    now = datetime.now(UTC)
    async with app.state.sessions() as session:
        assert await imap_changes.prune_history(session, now, 30) == 0
        assert await imap_changes.prune_history(session, now + timedelta(days=31), 30) == 1
        await session.commit()
    async with app.state.sessions() as session:
        left = await session.scalars(
            select(MailExpunged).where(MailExpunged.account_id == account_id)
        )
        assert left.all() == []
