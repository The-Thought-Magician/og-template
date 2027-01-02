"""IDLE against the test database: the change check of a folder, the waiting loop, and a client
that idles through the real connection.

The change check reads the real index of a folder. The waiting loop runs with a reader that the
test feeds, and the connection test sends DONE or lets the time limit pass, so no port is opened.
"""

import asyncio
import secrets
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime
from uuid import UUID, uuid4

import pytest
from fastapi import FastAPI

from app.mailserver import accounts, imap_changes, imap_idle, storage
from app.mailserver.imap_mailbox import Selected
from app.mailserver.imap_session import Connection, Shared
from app.mailserver.imap_wire import ProtocolError
from app.mailserver.settings_imap import ImapSettings
from app.mailserver.settings_mail import MailserverSettings
from tests.mailserver.fakes import FakeWriter, as_writer

NOW = datetime(2027, 1, 1, tzinfo=UTC)
PASSWORD = "correct horse battery"
MESSAGE = b"Subject: hi\r\n\r\nbody\r\n"


async def _mailbox(app: FastAPI) -> tuple[str, UUID]:
    """A new account with its default folders. Returns its address and its id."""
    domain = f"{secrets.token_hex(4)}.example"
    settings = MailserverSettings(_env_file=None, hostname="mail.example.com")  # pyright: ignore[reportCallIssue]
    async with app.state.sessions() as session:
        await accounts.add_domain(session, domain)
        account = await accounts.create_account(session, f"ann@{domain}", PASSWORD, settings)
        await session.commit()
        return f"ann@{domain}", account.id


async def _add(app: FastAPI, account_id: UUID, flags: tuple[str, ...] = ()) -> int:
    """Put one message in INBOX and return its UID."""
    async with app.state.sessions() as session:
        item = await storage.append(session, account_id, "INBOX", MESSAGE, flags, NOW)
        uid = item.uid
        await session.commit()
        return uid


async def _expunge(app: FastAPI, account_id: UUID) -> None:
    """EXPUNGE of INBOX, the way a client's EXPUNGE command does it."""
    async with app.state.sessions() as session:
        inbox = await storage.folder(session, account_id, "INBOX")
        selected = Selected(
            folder_id=inbox.id, name="INBOX", read_only=False, uidvalidity=inbox.uidvalidity
        )
        await imap_changes.expunge(session, account_id, selected, None)
        await session.commit()


async def _started(
    app: FastAPI, account_id: UUID, name: str = "INBOX", qresync: bool = False
) -> imap_idle.Watch:
    async with app.state.sessions() as session:
        folder = await storage.folder(session, account_id, name)
        folder_id = folder.id
    watch = imap_idle.Watch(app.state.sessions, account_id, folder_id, qresync)
    await watch.start()
    return watch


async def test_a_watch_with_no_folder_selected_reports_nothing(app: FastAPI) -> None:
    _, account_id = await _mailbox(app)
    watch = imap_idle.Watch(app.state.sessions, account_id, None, False)
    await watch.start()
    await _add(app, account_id)
    assert await watch.changes() == []


async def test_a_new_message_is_reported_once_as_the_new_count(app: FastAPI) -> None:
    _, account_id = await _mailbox(app)
    watch = await _started(app, account_id)
    await _add(app, account_id)
    assert await watch.changes() == [b"* 1 EXISTS\r\n"]
    assert await watch.changes() == []


async def test_a_flag_change_is_a_fetch_with_the_sequence_number(app: FastAPI) -> None:
    _, account_id = await _mailbox(app)
    await _add(app, account_id)
    await _add(app, account_id)
    watch = await _started(app, account_id)
    async with app.state.sessions() as session:
        folder = await storage.folder(session, account_id, "INBOX")
        [second] = await storage.items(session, folder, first_uid=2, last_uid=2)
        await storage.set_flags(session, account_id, [second], "add", ["\\Seen"])
        await session.commit()
    assert await watch.changes() == [b"* 2 FETCH (FLAGS (\\Seen))\r\n"]


async def test_removed_messages_are_reported_as_expunges_with_shifting_numbers(
    app: FastAPI,
) -> None:
    _, account_id = await _mailbox(app)
    await _add(app, account_id, ("\\Deleted",))
    await _add(app, account_id, ("\\Deleted",))
    await _add(app, account_id)
    watch = await _started(app, account_id)
    await _expunge(app, account_id)
    # The first removal moves the second message down to number 1, so it is reported as 1 too.
    assert await watch.changes() == [
        b"* 1 EXPUNGE\r\n",
        b"* 1 EXPUNGE\r\n",
        b"* 1 EXISTS\r\n",
    ]


async def test_after_a_removal_a_flag_change_uses_the_new_numbers(app: FastAPI) -> None:
    _, account_id = await _mailbox(app)
    await _add(app, account_id, ("\\Deleted",))
    await _add(app, account_id)
    await _add(app, account_id)
    watch = await _started(app, account_id)
    await _expunge(app, account_id)
    async with app.state.sessions() as session:
        folder = await storage.folder(session, account_id, "INBOX")
        [last] = await storage.items(session, folder, first_uid=3, last_uid=3)
        await storage.set_flags(session, account_id, [last], "add", ["\\Seen"])
        await session.commit()
    assert await watch.changes() == [
        b"* 1 EXPUNGE\r\n",
        b"* 2 EXISTS\r\n",
        b"* 2 FETCH (FLAGS (\\Seen))\r\n",
    ]


async def test_a_qresync_client_gets_the_removed_uids_as_vanished(app: FastAPI) -> None:
    _, account_id = await _mailbox(app)
    await _add(app, account_id, ("\\Deleted",))
    await _add(app, account_id, ("\\Deleted",))
    await _add(app, account_id)
    watch = await _started(app, account_id, qresync=True)
    await _expunge(app, account_id)
    assert await watch.changes() == [b"* VANISHED 1:2\r\n", b"* 1 EXISTS\r\n"]


@pytest.mark.parametrize("qresync", [False, True])
async def test_a_message_the_client_never_saw_and_that_was_removed_is_not_reported(
    app: FastAPI, qresync: bool
) -> None:
    _, account_id = await _mailbox(app)
    await _add(app, account_id)
    watch = await _started(app, account_id, qresync=qresync)
    await _add(app, account_id, ("\\Deleted",))
    await _expunge(app, account_id)
    assert await watch.changes() == []


async def test_a_folder_removed_after_start_is_refused_at_the_next_check(app: FastAPI) -> None:
    _, account_id = await _mailbox(app)
    async with app.state.sessions() as session:
        await storage.create_folder(session, account_id, "Work")
        await session.commit()
    watch = await _started(app, account_id, "Work")
    async with app.state.sessions() as session:
        await storage.delete_folder(session, account_id, "Work")
        await session.commit()
    await _add(app, account_id)  # the mailbox changes, so the check reads the folder
    with pytest.raises(storage.StorageError, match="the folder was removed"):
        await watch.changes()


async def test_start_refuses_an_unknown_mailbox_and_a_missing_folder(app: FastAPI) -> None:
    _, account_id = await _mailbox(app)
    with pytest.raises(storage.StorageError, match="the mailbox does not exist"):
        await imap_idle.Watch(app.state.sessions, uuid4(), None, False).start()
    with pytest.raises(storage.StorageError, match="the folder was removed"):
        await imap_idle.Watch(app.state.sessions, account_id, uuid4(), False).start()


async def test_changes_before_start_is_a_protocol_error(app: FastAPI) -> None:
    _, account_id = await _mailbox(app)
    watch = imap_idle.Watch(app.state.sessions, account_id, None, False)
    with pytest.raises(ProtocolError, match="IDLE was not started"):
        await watch.changes()


def _reader(*wire: bytes) -> asyncio.StreamReader:
    reader = asyncio.StreamReader()
    for part in wire:
        reader.feed_data(part)
    return reader


def _recorder() -> tuple[list[bytes], Callable[[bytes], Awaitable[None]]]:
    sent: list[bytes] = []

    async def send(data: bytes) -> None:
        sent.append(data)

    return sent, send


@pytest.mark.parametrize("line", [b"DONE\r\n", b"done\r\n"])
async def test_wait_ends_with_done_in_any_case(line: bytes) -> None:
    sent, send = _recorder()

    async def nothing() -> list[bytes]:
        return []

    result = await imap_idle.wait(_reader(line), send, nothing, 0.01, 5.0)
    assert result == "done"
    assert sent == []


async def test_wait_refuses_any_line_but_done() -> None:
    sent, send = _recorder()

    async def nothing() -> list[bytes]:
        return []

    with pytest.raises(ProtocolError, match="IDLE ends only with DONE"):
        await imap_idle.wait(_reader(b"A1 NOOP\r\n"), send, nothing, 0.01, 5.0)
    assert sent == []


async def test_wait_sends_the_changes_in_one_write_and_then_times_out() -> None:
    sent, send = _recorder()
    calls: list[int] = []

    async def check() -> list[bytes]:
        calls.append(1)
        if len(calls) == 1:
            return [b"* 1 EXISTS\r\n", b"* 1 FETCH (FLAGS ())\r\n"]
        return []

    result = await imap_idle.wait(_reader(), send, check, 0.01, 0.05)
    assert result == "timeout"
    assert sent == [b"* 1 EXISTS\r\n* 1 FETCH (FLAGS ())\r\n"]
    assert len(calls) > 1


async def test_done_that_arrives_during_a_check_ends_the_wait_after_that_check() -> None:
    sent, send = _recorder()
    reader = _reader()

    async def check() -> list[bytes]:
        reader.feed_data(b"DONE\r\n")
        return [b"* 2 EXISTS\r\n"]

    result = await imap_idle.wait(reader, send, check, 0.01, 5.0)
    assert result == "done"
    assert sent == [b"* 2 EXISTS\r\n"]


class Replies(FakeWriter):
    """The shared fake, plus an event that each write sets, so a test waits for a reply without
    polling."""

    def __init__(self) -> None:
        super().__init__()
        self.changed = asyncio.Event()

    def write(self, data: bytes) -> None:
        super().write(data)
        self.changed.set()


async def _until(writer: Replies, text: bytes) -> None:
    try:
        async with asyncio.timeout(10):
            while text not in writer.out:
                writer.changed.clear()
                await writer.changed.wait()
    except TimeoutError:
        pytest.fail(f"never saw {text!r}; the server wrote {writer.out!r}")


def _shared(app: FastAPI, poll: float, minutes: float) -> Shared:
    return Shared(
        sessions=app.state.sessions,
        mail=MailserverSettings(_env_file=None),  # pyright: ignore[reportCallIssue]
        imap=ImapSettings(
            _env_file=None,  # pyright: ignore[reportCallIssue]
            imap_plain_login=True,
            imap_poll_seconds=poll,
            imap_idle_minutes=minutes,
        ),
        tls_context=None,
    )


async def test_mail_that_arrives_during_idle_is_pushed_and_done_ends_it(app: FastAPI) -> None:
    user, account_id = await _mailbox(app)
    reader = _reader(f'a1 LOGIN {user} "{PASSWORD}"\r\na2 SELECT INBOX\r\na3 IDLE\r\n'.encode())
    writer = Replies()
    task = asyncio.create_task(Connection(_shared(app, 0.02, 5.0), reader, as_writer(writer)).run())
    await _until(writer, b"+ idling")
    await _add(app, account_id)
    await _until(writer, b"* 1 EXISTS\r\n")
    reader.feed_data(b"DONE\r\na4 LOGOUT\r\n")
    await asyncio.wait_for(task, 10)
    out = writer.out
    assert b"a3 OK IDLE terminated" in out
    assert b"a4 OK" in out


async def test_idle_ends_by_itself_when_the_time_limit_passes(app: FastAPI) -> None:
    user, _ = await _mailbox(app)
    reader = _reader(f'a1 LOGIN {user} "{PASSWORD}"\r\na2 SELECT INBOX\r\na3 IDLE\r\n'.encode())
    writer = Replies()
    task = asyncio.create_task(
        Connection(_shared(app, 0.01, 0.001), reader, as_writer(writer)).run()
    )
    await _until(writer, b"a3 OK IDLE terminated")
    reader.feed_data(b"a4 LOGOUT\r\n")
    await asyncio.wait_for(task, 10)
    assert b"a4 OK" in writer.out
