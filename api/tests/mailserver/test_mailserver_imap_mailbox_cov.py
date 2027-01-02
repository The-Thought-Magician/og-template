"""IMAP mailbox commands (LIST, LSUB, STATUS, CREATE, DELETE, RENAME, SUBSCRIBE, SELECT, QUOTA).

Each test runs a real IMAP conversation on one connection against the test database, and checks
the replies the client would read. The connection reads a fed stream and writes to a fake socket,
so no network port is opened.
"""

import asyncio
import re
import secrets

import pytest
from fastapi import FastAPI
from sqlalchemy import select

from app.mailserver import accounts, imap_mailbox
from app.mailserver.imap_session import Connection, Shared
from app.mailserver.settings_imap import ImapSettings
from app.mailserver.settings_mail import MailserverSettings
from app.mailserver.tables_mail import MailAccount
from tests.mailserver.fakes import FakeWriter, as_writer

PASSWORD = "correct horse battery"
MESSAGE = b"Subject: hi\r\n\r\nbody\r\n"
MIB = 1024 * 1024


async def _new_user(app: FastAPI) -> str:
    domain = f"{secrets.token_hex(4)}.example"
    settings = MailserverSettings(_env_file=None, hostname="mail.example.com")  # pyright: ignore[reportCallIssue]
    async with app.state.sessions() as session:
        await accounts.add_domain(session, domain)
        await accounts.create_account(session, f"ann@{domain}", PASSWORD, settings)
        await session.commit()
    return f"ann@{domain}"


def _shared(app: FastAPI) -> Shared:
    return Shared(
        sessions=app.state.sessions,
        mail=MailserverSettings(_env_file=None),  # pyright: ignore[reportCallIssue]
        imap=ImapSettings(_env_file=None, imap_plain_login=True),  # pyright: ignore[reportCallIssue]
        tls_context=None,
    )


def _stream(wire: bytes) -> asyncio.StreamReader:
    reader = asyncio.StreamReader()
    reader.feed_data(wire)
    reader.feed_eof()
    return reader


async def _talk(app: FastAPI, user: str, *commands: str | bytes) -> bytes:
    """Log in as user, send each command under its own tag (a2, a3, ...), and return all replies."""
    wire = [f'a1 LOGIN {user} "{PASSWORD}"\r\n'.encode()]
    for number, command in enumerate(commands, start=2):
        body = command.encode() if isinstance(command, str) else command
        wire.append(b"a%d " % number + body + b"\r\n")
    wire.append(b"a%d LOGOUT\r\n" % (len(commands) + 2))
    writer = FakeWriter()
    await Connection(_shared(app), _stream(b"".join(wire)), as_writer(writer)).run()
    return writer.out


def _reply(out: bytes, position: int) -> bytes:
    """The status line that answers the command at this position (0 is the first after LOGIN)."""
    prefix = b"a%d " % (position + 2)
    return next((line for line in out.split(b"\r\n") if line.startswith(prefix)), b"")


def _word(out: bytes, position: int) -> bytes:
    """OK, NO or BAD: the status word of the reply to the command at this position."""
    return _reply(out, position).split(b" ")[1]


def _untagged(out: bytes) -> list[bytes]:
    """The untagged replies after the greeting and before the BYE that LOGOUT sends."""
    lines = out.split(b"\r\n")[1:]
    return [line for line in lines if line.startswith(b"* ") and not line.startswith(b"* BYE")]


def _value(out: bytes, name: bytes) -> int:
    """The number after a name in a reply, such as HIGHESTMODSEQ 12 or [UIDVALIDITY 7]."""
    match = re.search(rb"\b%s (\d+)" % name, out)
    assert match is not None, name
    return int(match.group(1))


def _append(raw: bytes = MESSAGE, folder: str = "INBOX") -> bytes:
    return b"APPEND %s {%d}\r\n%s" % (folder.encode(), len(raw), raw)


async def test_list_shows_the_special_use_folders_with_their_attribute(app: FastAPI) -> None:
    user = await _new_user(app)
    out = await _talk(app, user, 'LIST "" "*"')
    assert _word(out, 0) == b"OK"
    assert b'* LIST (\\HasNoChildren \\Sent) "/" Sent' in _untagged(out)
    assert b'* LIST (\\HasNoChildren) "/" INBOX' in _untagged(out)


async def test_list_with_an_empty_pattern_names_only_the_hierarchy_delimiter(app: FastAPI) -> None:
    user = await _new_user(app)
    out = await _talk(app, user, 'LIST "" ""')
    assert _untagged(out) == [b'* LIST (\\Noselect) "/" ""']


async def test_list_selection_subscribed_hides_a_folder_that_was_unsubscribed(app: FastAPI) -> None:
    user = await _new_user(app)
    out = await _talk(app, user, "UNSUBSCRIBE Junk", 'LIST (SUBSCRIBED) "" "*"')
    assert _word(out, 0) == b"OK"
    names = [line.rsplit(b" ", 1)[1] for line in _untagged(out)]
    assert b"Junk" not in names
    assert b"Trash" in names


async def test_lsub_lists_only_the_subscribed_folders(app: FastAPI) -> None:
    user = await _new_user(app)
    out = await _talk(app, user, "UNSUBSCRIBE Junk", 'LSUB "" "*"')
    assert _word(out, 1) == b"OK"
    assert b'* LSUB (\\Sent) "/" Sent' in _untagged(out)
    assert not any(line.endswith(b" Junk") for line in _untagged(out))


async def test_list_return_status_reports_only_the_items_asked_for(app: FastAPI) -> None:
    user = await _new_user(app)
    out = await _talk(app, user, _append(), 'LIST "" "INBOX" RETURN (STATUS (MESSAGES UNSEEN))')
    assert _word(out, 1) == b"OK"
    assert b"* STATUS INBOX (MESSAGES 1 UNSEEN 1)" in _untagged(out)


@pytest.mark.parametrize(
    "command",
    [
        'LIST (BOGUS) "" "*"',
        'LIST "" "*" FOO (x)',
        'LIST "" "*" RETURN x',
        'LIST "" "*" RETURN (BOGUS)',
        'LIST "" "*" RETURN (STATUS)',
        'LIST "" "*" RETURN (STATUS x)',
        'LIST "" "*" RETURN (STATUS (BOGUS))',
        'LIST "" "*" RETURN (STATUS ())',
        "LIST",
    ],
)
async def test_list_refuses_an_option_or_argument_it_does_not_know(
    app: FastAPI, command: str
) -> None:
    user = await _new_user(app)
    out = await _talk(app, user, command)
    assert _word(out, 0) == b"BAD"
    assert not _untagged(out)


async def test_list_return_children_is_accepted_and_sends_no_status_lines(app: FastAPI) -> None:
    user = await _new_user(app)
    out = await _talk(app, user, 'LIST "" "INBOX" RETURN (CHILDREN)')
    assert _word(out, 1) == b"OK"
    assert [line for line in _untagged(out) if b"STATUS" in line] == []


async def test_status_reports_the_asked_counts_in_the_order_asked(app: FastAPI) -> None:
    user = await _new_user(app)
    out = await _talk(app, user, _append(), "STATUS INBOX (UNSEEN MESSAGES)")
    assert _word(out, 1) == b"OK"
    assert b"* STATUS INBOX (UNSEEN 1 MESSAGES 1)" in _untagged(out)


@pytest.mark.parametrize(
    "command",
    [
        "STATUS INBOX MESSAGES",
        "STATUS INBOX ()",
        "STATUS INBOX (BOGUS)",
        b"STATUS INBOX ({4}\r\nMESS)",
        "STATUS INBOX",
        "STATUS",
    ],
)
async def test_status_refuses_a_malformed_item_list(app: FastAPI, command: str | bytes) -> None:
    user = await _new_user(app)
    out = await _talk(app, user, command)
    assert _word(out, 0) == b"BAD"
    assert not _untagged(out)


async def test_status_of_a_missing_folder_is_a_no(app: FastAPI) -> None:
    user = await _new_user(app)
    out = await _talk(app, user, "STATUS Nowhere (MESSAGES)")
    assert _word(out, 0) == b"NO"


async def test_create_makes_a_folder_that_list_then_shows(app: FastAPI) -> None:
    user = await _new_user(app)
    out = await _talk(app, user, "CREATE Projects", 'LIST "" "*"')
    assert _word(out, 0) == b"OK"
    assert b'* LIST (\\HasNoChildren) "/" Projects' in _untagged(out)


async def test_create_refuses_special_use_options_and_the_inbox_name(app: FastAPI) -> None:
    user = await _new_user(app)
    out = await _talk(app, user, r"CREATE Projects (USE (\Sent))", "CREATE inbox")
    assert _word(out, 0) == b"NO"
    assert _word(out, 1) == b"NO"


async def test_delete_refuses_the_selected_folder_until_it_is_closed(app: FastAPI) -> None:
    user = await _new_user(app)
    out = await _talk(
        app,
        user,
        "CREATE Projects",
        "SELECT Projects",
        "DELETE Projects",
        "CLOSE",
        "DELETE Projects",
        "STATUS Projects (MESSAGES)",
    )
    assert _word(out, 2) == b"NO"
    assert _word(out, 3) == b"OK"
    assert _word(out, 4) == b"OK"
    assert _word(out, 5) == b"NO"


async def test_delete_refuses_inbox_and_a_name_that_is_missing(app: FastAPI) -> None:
    user = await _new_user(app)
    out = await _talk(app, user, "DELETE INBOX", "DELETE")
    assert _word(out, 0) == b"NO"
    assert _word(out, 1) == b"BAD"


async def test_rename_keeps_the_folder_and_its_name_changes(app: FastAPI) -> None:
    user = await _new_user(app)
    out = await _talk(app, user, "CREATE Projects", "RENAME Projects Work", 'LIST "" "*"')
    assert _word(out, 1) == b"OK"
    names = [line.rsplit(b" ", 1)[1] for line in _untagged(out)]
    assert b"Work" in names
    assert b"Projects" not in names


@pytest.mark.parametrize(
    ("command", "expected"),
    [
        ("RENAME Sent Other", b"NO"),
        ("RENAME Projects Trash", b"NO"),
        ("RENAME Projects Projects2", b"OK"),
        ("RENAME Nowhere Other", b"NO"),
        ("RENAME Projects", b"BAD"),
    ],
)
async def test_rename_refuses_special_use_taken_and_missing_folders(
    app: FastAPI, command: str, expected: bytes
) -> None:
    user = await _new_user(app)
    out = await _talk(app, user, "CREATE Projects", command)
    assert _word(out, 0) == b"OK"
    assert _word(out, 1) == expected


async def test_rename_of_inbox_moves_its_messages_and_leaves_inbox_empty(app: FastAPI) -> None:
    user = await _new_user(app)
    out = await _talk(
        app, user, _append(), "RENAME INBOX Old", "STATUS INBOX (MESSAGES)", "STATUS Old (MESSAGES)"
    )
    assert _word(out, 1) == b"OK"
    assert b"* STATUS INBOX (MESSAGES 0)" in _untagged(out)
    assert b"* STATUS Old (MESSAGES 1)" in _untagged(out)


async def test_rename_of_an_empty_inbox_creates_the_new_folder(app: FastAPI) -> None:
    user = await _new_user(app)
    out = await _talk(app, user, "RENAME INBOX Empty", "STATUS Empty (MESSAGES)")
    assert _word(out, 0) == b"OK"
    assert b"* STATUS Empty (MESSAGES 0)" in _untagged(out)


async def test_rename_of_inbox_tells_a_qresync_client_the_moved_uids_vanished(app: FastAPI) -> None:
    user = await _new_user(app)
    first = await _talk(
        app,
        user,
        _append(),
        "STATUS INBOX (UIDVALIDITY HIGHESTMODSEQ)",
        "RENAME INBOX Old",
    )
    assert _word(first, 2) == b"OK"
    since = _value(first, b"HIGHESTMODSEQ")
    uidvalidity = _value(first, b"UIDVALIDITY")
    second = await _talk(
        app, user, "ENABLE QRESYNC", f"SELECT INBOX (QRESYNC ({uidvalidity} {since}))"
    )
    assert _word(second, 1) == b"OK"
    assert b"* VANISHED (EARLIER) 1" in _untagged(second)


async def test_unsubscribed_folder_is_missing_from_lsub_until_subscribed_again(
    app: FastAPI,
) -> None:
    user = await _new_user(app)
    hidden = await _talk(app, user, "CREATE Projects", "UNSUBSCRIBE Projects", 'LSUB "" "*"')
    assert _word(hidden, 1) == b"OK"
    assert not any(line.endswith(b" Projects") for line in _untagged(hidden))
    shown = await _talk(app, user, "SUBSCRIBE Projects", 'LSUB "" "*"', "SUBSCRIBE Nowhere")
    assert any(line.endswith(b" Projects") for line in _untagged(shown))
    assert _word(shown, 2) == b"NO"


async def test_select_reports_read_write_and_examine_reports_read_only(app: FastAPI) -> None:
    user = await _new_user(app)
    out = await _talk(app, user, "SELECT INBOX", "EXAMINE INBOX")
    assert b"[READ-WRITE] SELECT completed" in _reply(out, 0)
    assert b"[READ-ONLY] EXAMINE completed" in _reply(out, 1)
    assert out.count(b"PERMANENTFLAGS") == 1


@pytest.mark.parametrize(
    "command",
    [
        "SELECT INBOX CONDSTORE",
        "SELECT INBOX (BOGUS)",
        "SELECT INBOX (QRESYNC (1 1))",
        "SELECT",
    ],
)
async def test_select_refuses_a_malformed_option(app: FastAPI, command: str) -> None:
    user = await _new_user(app)
    out = await _talk(app, user, command)
    assert _word(out, 0) == b"BAD"


async def test_select_of_a_missing_folder_is_a_no(app: FastAPI) -> None:
    user = await _new_user(app)
    out = await _talk(app, user, "SELECT Nowhere")
    assert _word(out, 0) == b"NO"


async def test_select_with_condstore_reports_the_highest_modseq(app: FastAPI) -> None:
    user = await _new_user(app)
    out = await _talk(app, user, "SELECT INBOX (CONDSTORE)")
    assert _word(out, 0) == b"OK"
    assert b"* OK [HIGHESTMODSEQ " in out


async def test_qresync_sends_the_uids_removed_and_the_flags_changed_since_the_client_state(
    app: FastAPI,
) -> None:
    user = await _new_user(app)
    first = await _talk(
        app,
        user,
        _append(),
        _append(),
        "SELECT INBOX",
        r"STORE 1 +FLAGS (\Seen)",
        r"STORE 2 +FLAGS (\Deleted)",
        "EXPUNGE",
    )
    assert _word(first, 5) == b"OK"
    since = _value(first, b"HIGHESTMODSEQ")
    uidvalidity = _value(first, b"UIDVALIDITY")
    second = await _talk(
        app, user, "ENABLE QRESYNC", f"SELECT INBOX (QRESYNC ({uidvalidity} {since}))"
    )
    lines = _untagged(second)
    assert b"* VANISHED (EARLIER) 2" in lines
    assert any(line.startswith(b"* 1 FETCH (UID 1 FLAGS (\\Seen) MODSEQ (") for line in lines)


async def test_qresync_with_another_uidvalidity_reports_nothing_removed(app: FastAPI) -> None:
    user = await _new_user(app)
    first = await _talk(
        app, user, _append(), "SELECT INBOX", "STORE 1 +FLAGS (\\Deleted)", "EXPUNGE"
    )
    since = _value(first, b"HIGHESTMODSEQ")
    uidvalidity = _value(first, b"UIDVALIDITY")
    second = await _talk(
        app, user, "ENABLE QRESYNC", f"SELECT INBOX (QRESYNC ({uidvalidity + 1} {since}))"
    )
    assert _word(second, 1) == b"OK"
    assert not any(b"VANISHED" in line for line in _untagged(second))


async def test_qresync_known_uids_limit_the_vanished_list(app: FastAPI) -> None:
    user = await _new_user(app)
    first = await _talk(
        app,
        user,
        _append(),
        _append(),
        _append(),
        "SELECT INBOX",
        r"STORE 2:3 +FLAGS (\Deleted)",
        "EXPUNGE",
    )
    since = _value(first, b"HIGHESTMODSEQ")
    uidvalidity = _value(first, b"UIDVALIDITY")
    everything = await _talk(
        app, user, "ENABLE QRESYNC", f"SELECT INBOX (QRESYNC ({uidvalidity} {since}))"
    )
    assert b"* VANISHED (EARLIER) 2:3" in _untagged(everything)
    known = await _talk(
        app,
        user,
        "ENABLE QRESYNC",
        f'SELECT INBOX (QRESYNC ({uidvalidity} {since} "2"))',
    )
    assert b"* VANISHED (EARLIER) 2" in _untagged(known)


@pytest.mark.parametrize(
    "command",
    [
        "SELECT INBOX (QRESYNC (5))",
        "SELECT INBOX (QRESYNC (x 1))",
        'SELECT INBOX (QRESYNC (1 2 "1:x"))',
    ],
)
async def test_qresync_refuses_a_malformed_resync_data(app: FastAPI, command: str) -> None:
    user = await _new_user(app)
    out = await _talk(app, user, "ENABLE QRESYNC", command)
    assert _word(out, 1) == b"BAD"


def test_uid_set_writes_sorted_numbers_as_ranges() -> None:
    assert imap_mailbox.uid_set([1, 2, 3, 5, 7, 8]) == b"1:3,5,7:8"
    assert imap_mailbox.uid_set([4]) == b"4"
    assert imap_mailbox.uid_set([]) == b""


@pytest.mark.parametrize(("used", "shown"), [(0, 0), (1, 1), (1024, 1), (1025, 2), (1500, 2)])
async def test_getquota_reports_the_storage_in_kibibytes_rounded_up(
    app: FastAPI, used: int, shown: int
) -> None:
    user = await _new_user(app)
    async with app.state.sessions() as session:
        account = await session.scalar(select(MailAccount))
        assert account is not None
        account.used_bytes = used
        account.quota_bytes = 10 * MIB
        await session.commit()
    out = await _talk(app, user, 'GETQUOTA ""')
    assert _word(out, 0) == b"OK"
    assert b'* QUOTA "" (STORAGE %d 10240)' % shown in _untagged(out)


async def test_getquota_with_another_root_name_is_a_no(app: FastAPI) -> None:
    user = await _new_user(app)
    out = await _talk(app, user, 'GETQUOTA "Projects"')
    assert _word(out, 0) == b"NO"


async def test_getquotaroot_names_the_folder_and_the_account_quota(app: FastAPI) -> None:
    user = await _new_user(app)
    out = await _talk(app, user, "GETQUOTAROOT INBOX", "GETQUOTAROOT Nowhere")
    assert _word(out, 0) == b"OK"
    lines = _untagged(out)
    assert b'* QUOTAROOT INBOX ""' in lines
    assert any(line.startswith(b'* QUOTA "" (STORAGE ') for line in lines)
    assert _word(out, 1) == b"NO"
