"""Review fixes of the IMAP and ManageSieve halves, without a network or a database.

Pins: deep nesting in a command, reply text that carries line breaks from the client, sign-in
limits before log in, STARTTLS with bytes behind it, connection slots per address, folder names
that break replies, a LIST pattern that can run long, and the light index that IDLE and QRESYNC
read.
"""

import asyncio
import uuid
from collections.abc import Callable, Coroutine
from ssl import SSLContext
from typing import Never

import pytest
from sqlalchemy.dialects import postgresql

from app.mailserver import imap_mailbox, imap_server, managesieve, sieve_parse, storage
from app.mailserver.imap_session import (
    COMMAND_TIMEOUT_SECONDS,
    PRE_AUTH_LITERAL_BYTES,
    PRE_AUTH_TIMEOUT_SECONDS,
    Connection,
    Shared,
)
from app.mailserver.imap_wire import Command, ProtocolError, parse_command, tagged
from app.mailserver.settings_imap import ImapSettings
from app.mailserver.settings_mail import MailserverSettings
from app.mailserver.tables_mail import MailAccount
from tests.mailserver.fakes import (
    FakeWriter,
    as_writer,
    make_tls_context,
    refusing_session,
    refusing_sessions,
)

# What imap_server and managesieve hand to asyncio.start_server as the client callback.
Handle = Callable[[asyncio.StreamReader, asyncio.StreamWriter], Coroutine[object, object, None]]


def make_shared(tls: SSLContext | None = None, imap: ImapSettings | None = None) -> Shared:
    if imap is None:
        imap = ImapSettings()
    return Shared(
        sessions=refusing_sessions(),
        mail=MailserverSettings(),
        imap=imap,
        tls_context=tls,
    )


def make_connection(
    data: bytes = b"", *, tls: SSLContext | None = None, writer: FakeWriter | None = None
) -> tuple[Connection, FakeWriter]:
    reader = asyncio.StreamReader()
    reader.feed_data(data)
    reader.feed_eof()
    writer = writer or FakeWriter()
    return Connection(make_shared(tls), reader, as_writer(writer)), writer


def test_lists_nested_too_deep_are_refused_before_recursion() -> None:
    with pytest.raises(ProtocolError):
        parse_command("a1 SEARCH " + "(" * 40 + ")" * 40, [])


def test_ordinary_nesting_still_parses() -> None:
    command = parse_command("a1 SEARCH (OR (FROM x) (NOT (TO y)))", [])
    assert command.name == "SEARCH"
    assert command.args[0][0] == "OR"


def test_reply_text_from_the_client_stays_on_one_line() -> None:
    reply = tagged("a1", "NO", "bad name\r\n* OK fake\r\nmore")
    assert reply.count(b"\r\n") == 1
    assert reply.endswith(b"\r\n")
    assert b"\r\n*" not in reply


def test_reply_text_with_a_nul_or_del_is_made_plain() -> None:
    reply = tagged("a1", "BAD", "x\x00y\x7fz")
    assert b"\x00" not in reply
    assert b"\x7f" not in reply


async def test_before_sign_in_a_literal_and_a_command_are_small() -> None:
    conn, _ = make_connection()
    assert conn.literal_limit() == PRE_AUTH_LITERAL_BYTES
    assert conn.command_timeout() == PRE_AUTH_TIMEOUT_SECONDS


async def test_after_sign_in_the_full_limits_apply() -> None:
    conn, _ = make_connection()
    conn.account_id = uuid.uuid4()
    assert conn.literal_limit() == conn.imap.imap_max_literal_bytes
    assert conn.command_timeout() == COMMAND_TIMEOUT_SECONDS


async def test_starttls_is_refused_when_bytes_are_already_behind_it() -> None:
    conn, writer = make_connection(b"a2 CAPABILITY\r\n", tls=make_tls_context())
    await conn._starttls("a1")
    assert b"a1 BAD send nothing after STARTTLS" in writer.out
    assert conn.closing is True
    assert writer.tls_started is False


async def test_starttls_runs_when_nothing_follows() -> None:
    conn, writer = make_connection(b"", tls=make_tls_context())
    await conn._starttls("a1")
    assert writer.tls_started is True
    assert conn.tls is True


async def test_one_address_cannot_take_every_imap_slot(monkeypatch: pytest.MonkeyPatch) -> None:
    gate = asyncio.Event()
    captured: dict[str, Handle] = {}

    class Held:
        def __init__(
            self,
            shared: Shared,
            reader: asyncio.StreamReader,
            writer: asyncio.StreamWriter,
            tls: bool = False,
        ) -> None:
            self.reader = reader

        async def run(self) -> None:
            await gate.wait()

    async def fake_start(handle: Handle, **options: object) -> object:
        captured["handle"] = handle
        return object()

    monkeypatch.setattr(imap_server.asyncio, "start_server", fake_start)
    monkeypatch.setattr(imap_server, "Connection", Held)
    shared = make_shared(imap=ImapSettings(imap_max_connections=10, imap_max_connections_per_ip=1))
    await imap_server.listen(shared, 1, host="127.0.0.1")
    handle = captured["handle"]
    first = asyncio.create_task(
        handle(asyncio.StreamReader(), as_writer(FakeWriter(peer="192.0.2.1")))
    )
    await asyncio.sleep(0)
    second = FakeWriter(peer="192.0.2.1")
    await handle(asyncio.StreamReader(), as_writer(second))
    assert b"* BYE too many connections" in second.out
    gate.set()
    await first


async def test_manage_sieve_slot_per_address_is_also_limited(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    gate = asyncio.Event()
    captured: dict[str, Handle] = {}

    class Held:
        def __init__(
            self, shared: Shared, reader: asyncio.StreamReader, writer: asyncio.StreamWriter
        ) -> None:
            pass

        async def run(self) -> None:
            await gate.wait()

    async def fake_start(handle: Handle, **options: object) -> object:
        captured["handle"] = handle
        return object()

    monkeypatch.setattr(managesieve.asyncio, "start_server", fake_start)
    monkeypatch.setattr(managesieve, "ManageConnection", Held)
    shared = make_shared(imap=ImapSettings(imap_max_connections=10, imap_max_connections_per_ip=1))
    await managesieve.listen(shared, 1, host="127.0.0.1")
    handle = captured["handle"]
    first = asyncio.create_task(
        handle(asyncio.StreamReader(), as_writer(FakeWriter(peer="192.0.2.7")))
    )
    await asyncio.sleep(0)
    second = FakeWriter(peer="192.0.2.7")
    await handle(asyncio.StreamReader(), as_writer(second))
    assert b'BYE "too many connections' in second.out
    gate.set()
    await first


async def test_manage_sieve_before_sign_in_has_small_limits() -> None:
    reader = asyncio.StreamReader()
    conn = managesieve.ManageConnection(make_shared(), reader, as_writer(FakeWriter()))
    assert conn.literal_limit() == PRE_AUTH_LITERAL_BYTES
    assert conn.command_timeout() == PRE_AUTH_TIMEOUT_SECONDS
    conn.account_id = uuid.uuid4()
    assert conn.literal_limit() == managesieve.SCRIPT_LITERAL_BYTES


async def test_manage_sieve_starttls_is_refused_with_bytes_behind_it() -> None:
    reader = asyncio.StreamReader()
    reader.feed_data(b"NOOP\r\n")
    writer = FakeWriter()
    conn = managesieve.ManageConnection(
        make_shared(tls=make_tls_context()), reader, as_writer(writer)
    )
    await conn._starttls()
    assert b'NO "send nothing after STARTTLS' in writer.out
    assert conn.closing is True
    assert writer.tls_started is False


@pytest.mark.parametrize(
    "pattern,name,expected",
    [
        ("*", "Sent", True),
        ("Sent", "Sent", True),
        ("Sent", "sent", False),
        ("inbox", "INBOX", True),
        ("Dr%", "Drafts", True),
        ("%", "a/b", False),
        ("*/*", "a/b", True),
        ("*b", "a/b", True),
        ("", "", True),
        ("?", "x", False),
    ],
)
def test_list_patterns_match_as_before(pattern: str, name: str, expected: bool) -> None:
    assert imap_mailbox._pattern(pattern, name) is expected


def test_list_pattern_with_many_wildcards_is_quick() -> None:
    # A backtracking regular expression would take exponential time on this.
    assert imap_mailbox._pattern("*a" * 200 + "*b", "a" * 300) is False


async def test_list_pattern_length_is_limited_before_any_lookup() -> None:
    with pytest.raises(ProtocolError):
        await imap_mailbox.list_folders(
            refusing_session(), MailAccount(id=uuid.uuid4()), ["", "*" * 600], lsub=False
        )


@pytest.mark.parametrize(
    "name", ['"x', "a\\b", "a/b", "a\r\nb", "a\x7fb", "INBOX", "   ", "x" * 256]
)
def test_folder_names_that_break_replies_are_refused(name: str) -> None:
    with pytest.raises(storage.StorageError):
        storage.check_folder_name(name)


def test_plain_folder_names_are_kept() -> None:
    assert storage.check_folder_name("  Projects 2026  ") == "Projects 2026"


async def test_create_folder_checks_the_name_before_it_touches_the_database() -> None:
    with pytest.raises(storage.StorageError):
        await storage.create_folder(refusing_session(), uuid.uuid4(), "a\r\nb")


def test_index_query_never_reads_the_message_bytes() -> None:
    sql = str(storage.index_query(uuid.uuid4()).compile(dialect=postgresql.dialect()))
    assert "raw" not in sql
    assert "ORDER BY" in sql


def test_sieve_blocks_nested_too_deep_are_refused() -> None:
    with pytest.raises(sieve_parse.SieveError):
        sieve_parse.parse("if true {" * 25 + "keep;" + "}" * 25)


def test_sieve_blocks_nested_a_little_are_kept() -> None:
    nodes = sieve_parse.parse("if true {" * 5 + "keep;" + "}" * 5)
    assert nodes[0].name == "if"


async def test_a_failed_imap_command_logs_only_the_kind_of_error(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    async def boom(self: Connection, cmd: Command) -> Never:
        raise RuntimeError("the message said secret words")

    monkeypatch.setattr(Connection, "_route", boom)
    conn, writer = make_connection()
    await conn.dispatch(Command(tag="a1", name="NOOP", args=[]))
    assert b"a1 NO the server could not do that now" in writer.out
    assert "RuntimeError" in caplog.text
    assert "secret words" not in caplog.text
