"""IMAP message commands (FETCH, SEARCH, STORE) with their UID forms, CONDSTORE and QRESYNC.

Each test runs a real IMAP conversation on one connection against the test database, and checks
the replies the client would read. The connection reads a fed stream and writes to a fake socket,
so no network port is opened.
"""

import asyncio
import re
import secrets
import uuid

import pytest
from fastapi import FastAPI

from app.mailserver import accounts, imap_messages, storage
from app.mailserver.imap_mailbox import Selected
from app.mailserver.imap_session import Connection, Shared
from app.mailserver.settings_imap import ImapSettings
from app.mailserver.settings_mail import MailserverSettings
from tests.mailserver.fakes import FakeWriter, as_writer

PASSWORD = "correct horse battery"
MESSAGE = b"Subject: hi\r\n\r\nbody\r\n"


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


def _status_line(out: bytes, position: int) -> bytes:
    """The tagged reply to the command at this position (0 is the first after LOGIN)."""
    prefix = b"a%d " % (position + 2)
    return next((line for line in out.split(b"\r\n") if line.startswith(prefix)), b"")


def _word(out: bytes, position: int) -> bytes:
    """OK, NO or BAD: the status word of the reply to the command at this position."""
    return _status_line(out, position).split(b" ")[1]


def _untagged(out: bytes) -> list[bytes]:
    """The untagged replies after the greeting and before the BYE that LOGOUT sends."""
    lines = out.split(b"\r\n")[1:]
    return [line for line in lines if line.startswith(b"* ") and not line.startswith(b"* BYE")]


def _value(out: bytes, name: bytes) -> int:
    """The number after a name in a reply, such as HIGHESTMODSEQ 12."""
    match = re.search(rb"\b%s (\d+)" % name, out)
    assert match is not None, name
    return int(match.group(1))


def _append(raw: bytes = MESSAGE) -> bytes:
    return b"APPEND INBOX {%d}\r\n%s" % (len(raw), raw)


async def test_a_folder_removed_while_selected_asks_for_a_new_select(app: FastAPI) -> None:
    selected = Selected(folder_id=uuid.uuid4(), name="Gone", read_only=False, uidvalidity=1)
    async with app.state.sessions() as session:
        with pytest.raises(storage.StorageError, match="select it again"):
            await imap_messages.load(session, selected)


async def test_changedsince_lists_only_the_messages_changed_after_the_client_state(
    app: FastAPI,
) -> None:
    user = await _new_user(app)
    first = await _talk(app, user, _append(), _append(), "SELECT INBOX (CONDSTORE)")
    since = _value(first, b"HIGHESTMODSEQ")
    second = await _talk(
        app,
        user,
        "SELECT INBOX (CONDSTORE)",
        r"STORE 2 +FLAGS.SILENT (\Flagged)",
        f"FETCH 1:* (FLAGS) (CHANGEDSINCE {since})",
    )
    assert _word(second, 2) == b"OK"
    fetched = [line for line in _untagged(second) if b" FETCH " in line]
    assert len(fetched) == 1, fetched
    assert fetched[0].startswith(b"* 2 FETCH (FLAGS (\\Flagged) MODSEQ (")


async def test_changedsince_with_vanished_reports_the_removed_uids_in_the_set(app: FastAPI) -> None:
    user = await _new_user(app)
    first = await _talk(app, user, _append(), _append(), "SELECT INBOX (CONDSTORE)")
    since = _value(first, b"HIGHESTMODSEQ")
    second = await _talk(
        app,
        user,
        "SELECT INBOX",
        r"STORE 2 +FLAGS (\Deleted)",
        "EXPUNGE",
        f"UID FETCH 1:* (FLAGS) (CHANGEDSINCE {since} VANISHED)",
    )
    assert _word(second, 3) == b"OK"
    assert b"* VANISHED 2" in _untagged(second)


async def test_vanished_uids_outside_the_set_are_not_reported(app: FastAPI) -> None:
    user = await _new_user(app)
    first = await _talk(app, user, _append(), _append(), "SELECT INBOX (CONDSTORE)")
    since = _value(first, b"HIGHESTMODSEQ")
    second = await _talk(
        app,
        user,
        "SELECT INBOX",
        r"STORE 2 +FLAGS (\Deleted)",
        "EXPUNGE",
        f"UID FETCH 1 (FLAGS) (CHANGEDSINCE {since} VANISHED)",
    )
    assert _word(second, 3) == b"OK"
    assert not any(b"VANISHED" in line for line in _untagged(second))


@pytest.mark.parametrize(
    "command",
    [
        "FETCH 1",
        "FETCH 1 (FLAGS) (VANISHED) x",
        "FETCH 1 (FLAGS) CHANGEDSINCE",
        "FETCH 1 (FLAGS) (CHANGEDSINCE)",
        "FETCH 1 (FLAGS) (CHANGEDSINCE x)",
        "FETCH 1 (FLAGS) (BOGUS)",
    ],
)
async def test_fetch_refuses_a_malformed_set_or_modifier(app: FastAPI, command: str) -> None:
    user = await _new_user(app)
    out = await _talk(app, user, _append(), "SELECT INBOX", command)
    assert _word(out, 2) == b"BAD"


async def test_an_empty_modifier_list_changes_nothing(app: FastAPI) -> None:
    user = await _new_user(app)
    out = await _talk(app, user, _append(), "SELECT INBOX", "FETCH 1 (FLAGS) ()")
    assert _word(out, 2) == b"OK"
    assert b"* 1 FETCH (FLAGS ())" in _untagged(out)


async def test_fetch_of_a_body_section_sets_seen_unless_it_is_peeked_or_read_only(
    app: FastAPI,
) -> None:
    user = await _new_user(app)
    out = await _talk(
        app,
        user,
        _append(),
        "SELECT INBOX",
        "FETCH 1 (BODY[])",
        "SEARCH SEEN",
    )
    assert _word(out, 2) == b"OK"
    assert b"* 1 FETCH (BODY[] {" in out
    assert b"FLAGS (\\Seen)" in out
    assert b"* SEARCH 1" in _untagged(out)


async def test_fetch_of_a_body_section_does_not_set_seen_on_a_read_only_folder(
    app: FastAPI,
) -> None:
    user = await _new_user(app)
    out = await _talk(
        app,
        user,
        _append(),
        "EXAMINE INBOX",
        "FETCH 1 (BODY[])",
        "SEARCH UNSEEN",
    )
    assert _word(out, 2) == b"OK"
    assert b"* SEARCH 1" in _untagged(out)


async def test_search_return_reports_min_max_count_and_all(app: FastAPI) -> None:
    user = await _new_user(app)
    out = await _talk(
        app,
        user,
        _append(),
        _append(),
        _append(),
        "SELECT INBOX",
        r"STORE 2 +FLAGS (\Seen)",
        "SEARCH RETURN (MIN MAX COUNT ALL) ALL",
        "UID SEARCH RETURN (COUNT MIN) SEEN",
    )
    assert _word(out, 5) == b"OK"
    assert _word(out, 6) == b"OK"
    assert b'* ESEARCH (TAG "a7") MIN 1 MAX 3 COUNT 3 ALL 1:3' in _untagged(out)
    assert b'* ESEARCH (TAG "a8") UID MIN 2 COUNT 1' in _untagged(out)


async def test_search_return_reports_only_the_options_asked_for(app: FastAPI) -> None:
    user = await _new_user(app)
    out = await _talk(
        app,
        user,
        _append(),
        _append(),
        "SELECT INBOX",
        "SEARCH RETURN (MIN ALL) ALL",
    )
    assert _word(out, 3) == b"OK"
    assert b'* ESEARCH (TAG "a5") MIN 1 ALL 1:2' in _untagged(out)


async def test_search_return_with_no_match_omits_min_max_and_all(app: FastAPI) -> None:
    user = await _new_user(app)
    out = await _talk(
        app,
        user,
        _append(),
        "SELECT INBOX",
        "SEARCH RETURN (MIN MAX COUNT ALL) DELETED",
    )
    assert _word(out, 2) == b"OK"
    assert b'* ESEARCH (TAG "a4") COUNT 0' in _untagged(out)


async def test_search_without_return_lists_sequence_numbers_or_uids(app: FastAPI) -> None:
    user = await _new_user(app)
    out = await _talk(
        app,
        user,
        _append(),
        _append(),
        "SELECT INBOX",
        "SEARCH DELETED",
        "UID SEARCH ALL",
    )
    assert _word(out, 3) == b"OK"
    assert _word(out, 4) == b"OK"
    assert b"* SEARCH" in _untagged(out)
    assert b"* SEARCH 1 2" in _untagged(out)


@pytest.mark.parametrize(
    "command",
    [
        "SEARCH RETURN",
        "SEARCH RETURN ALL",
        "SEARCH RETURN (SAVE) ALL",
    ],
)
async def test_search_return_refuses_a_malformed_list_or_save(app: FastAPI, command: str) -> None:
    user = await _new_user(app)
    out = await _talk(app, user, _append(), "SELECT INBOX", command)
    assert _word(out, 2) == b"BAD"


async def test_silent_store_changes_flags_without_a_reply_line(app: FastAPI) -> None:
    user = await _new_user(app)
    out = await _talk(
        app,
        user,
        _append(),
        "SELECT INBOX",
        r"STORE 1 +FLAGS.SILENT (\Seen)",
        "SEARCH SEEN",
    )
    assert _word(out, 2) == b"OK"
    assert not any(line.startswith(b"* 1 FETCH") for line in _untagged(out))
    assert b"* SEARCH 1" in _untagged(out)


async def test_store_with_a_flag_list_as_a_bare_atom_is_replace(app: FastAPI) -> None:
    user = await _new_user(app)
    out = await _talk(
        app,
        user,
        _append(),
        "SELECT INBOX",
        r"STORE 1 FLAGS \Flagged",
        "FETCH 1 (FLAGS)",
    )
    assert _word(out, 2) == b"OK"
    assert b"* 1 FETCH (FLAGS (\\Flagged))" in _untagged(out)


@pytest.mark.parametrize(
    "command",
    [
        "STORE 1",
        "STORE 1 +FLAGS",
        "STORE 1 (UNCHANGEDSINCE 1) +FLAGS",
        "STORE 1 BOGUS (\\Seen)",
        r"STORE 1 +FLAGS \Seen (\Flagged)",
        "STORE 1 (UNCHANGEDSINCE) +FLAGS (\\Seen)",
        "STORE 1 (UNCHANGEDSINCE x) +FLAGS (\\Seen)",
        "STORE 1 (FOO 1) +FLAGS (\\Seen)",
    ],
)
async def test_store_refuses_a_malformed_set_operation_or_modifier(
    app: FastAPI, command: str
) -> None:
    user = await _new_user(app)
    out = await _talk(app, user, _append(), "SELECT INBOX", command)
    assert _word(out, 2) == b"BAD"


async def test_store_on_a_read_only_folder_is_a_no(app: FastAPI) -> None:
    user = await _new_user(app)
    out = await _talk(app, user, _append(), "EXAMINE INBOX", r"STORE 1 +FLAGS (\Seen)")
    assert _word(out, 2) == b"NO"


async def test_unchanged_since_reports_the_messages_modified_after_it(app: FastAPI) -> None:
    user = await _new_user(app)
    first = await _talk(app, user, _append(), "SELECT INBOX (CONDSTORE)")
    since = _value(first, b"HIGHESTMODSEQ")
    second = await _talk(
        app,
        user,
        "SELECT INBOX (CONDSTORE)",
        r"STORE 1 +FLAGS (\Flagged)",
        f"STORE 1 (UNCHANGEDSINCE {since}) +FLAGS (\\Seen)",
        "FETCH 1 (FLAGS)",
    )
    assert _word(second, 2) == b"OK"
    assert b"[MODIFIED 1]" in _status_line(second, 2)
    assert b"* 1 FETCH (FLAGS (\\Flagged))" in _untagged(second)


async def test_unchanged_since_that_matches_changes_and_reports_the_modseq(app: FastAPI) -> None:
    user = await _new_user(app)
    out = await _talk(
        app,
        user,
        _append(),
        "SELECT INBOX (CONDSTORE)",
        r"STORE 1 (UNCHANGEDSINCE 999999) +FLAGS (\Seen)",
    )
    assert _word(out, 2) == b"OK"
    fetched = [line for line in _untagged(out) if line.startswith(b"* 1 FETCH")]
    assert fetched and b"FLAGS (\\Seen)" in fetched[0] and b"MODSEQ (" in fetched[0]
