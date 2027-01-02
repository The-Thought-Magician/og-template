"""Review fixes of the SMTP listener and the shared guards, without a network or a database.

Each test pins one fault that the review found: SMTP smuggling through bare line breaks in DATA,
STARTTLS injection, a port without a certificate, unlimited sign-in answers, connection slots,
sessions without an end, and names with line breaks in the header fields.
"""

import asyncio
from ssl import SSLContext
from typing import Never

import pytest

from app.mailserver import guard, queue, smtpd
from app.mailserver.settings_mail import MailserverSettings
from tests.mailserver.fakes import (
    FakeLookup,
    FakeWriter,
    as_writer,
    make_tls_context,
    refusing_sessions,
)


def make_server(
    mode: str = smtpd.MODE_MX,
    tls: SSLContext | None = None,
    settings: MailserverSettings | None = None,
) -> smtpd.Server:
    if settings is None:
        settings = MailserverSettings(hostname="mx.test.example")
    return smtpd.Server(
        sessions=refusing_sessions(),
        settings=settings,
        lookup=FakeLookup(),
        mode=mode,
        tls_context=tls,
    )


def make_connection(
    data: bytes = b"", *, server: smtpd.Server | None = None, writer: FakeWriter | None = None
) -> tuple[smtpd.Connection, FakeWriter]:
    reader = asyncio.StreamReader()
    reader.feed_data(data)
    reader.feed_eof()
    server = server or make_server()
    writer = writer or FakeWriter()
    return smtpd.Connection(server, reader, as_writer(writer), "192.0.2.1"), writer


async def test_bare_line_feed_in_data_is_refused_and_never_stored(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    conn, writer = make_connection(b"Subject: x\nBody\r\n.\r\n")
    conn.tx = smtpd.Transaction(
        sender="a@remote.example", recipients=[queue.Recipient("user@example.com")]
    )

    async def no_store(raw: bytes) -> None:
        raise AssertionError("a message with a bare line feed was stored")

    monkeypatch.setattr(conn, "_finish", no_store)
    assert await conn.data("") is True
    assert b"554 5.6.0" in writer.out
    assert conn.tx is None


async def test_dot_line_with_a_bare_line_feed_does_not_end_the_message(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # The smuggling shape: the first server ends the message at "\n.\n", and the second one does
    # not.
    conn, writer = make_connection(b".\nMAIL FROM:<evil@remote.example>\r\n.\r\n")
    conn.tx = smtpd.Transaction(
        sender="a@remote.example", recipients=[queue.Recipient("user@example.com")]
    )

    async def no_store(raw: bytes) -> None:
        raise AssertionError("the smuggled part was accepted")

    monkeypatch.setattr(conn, "_finish", no_store)
    await conn.data("")
    assert b"554 5.6.0" in writer.out


async def test_bare_carriage_return_in_data_is_refused() -> None:
    conn, writer = make_connection(b"Subject: a\rb\r\n.\r\n")
    conn.tx = smtpd.Transaction(
        sender="a@remote.example", recipients=[queue.Recipient("user@example.com")]
    )
    await conn.data("")
    assert b"554 5.6.0" in writer.out


def test_is_line_needs_crlf_and_no_other_break() -> None:
    assert smtpd._is_line(b"ok\r\n")
    assert not smtpd._is_line(b"ok\n")
    assert not smtpd._is_line(b"a\rb\r\n")
    assert not smtpd._is_line(b"a\nb\r\n")


async def test_starttls_is_refused_when_bytes_follow_it() -> None:
    # Pipelined input read before the handshake would be taken as part of the encrypted session.
    server = make_server(tls=make_tls_context())
    conn, writer = make_connection(b"MAIL FROM:<a@remote.example>\r\n", server=server)
    assert await conn.starttls("") is False
    assert b"503 5.5.1 nothing may follow STARTTLS" in writer.out
    assert writer.tls_started is False


async def test_starttls_runs_when_nothing_follows() -> None:
    server = make_server(tls=make_tls_context())
    conn, writer = make_connection(b"", server=server)
    assert await conn.starttls("") is True
    assert writer.tls_started is True
    assert conn.tls is True


async def test_hello_name_with_a_control_character_is_refused() -> None:
    conn, writer = make_connection()
    assert await conn._hello("mx\rbad", True) is True
    assert b"501 5.5.4" in writer.out
    assert conn.helo == ""


async def test_sender_with_a_space_is_refused_before_any_lookup() -> None:
    conn, writer = make_connection()
    conn.helo = "client.example"
    await conn.mail("FROM:<a b@remote.example>")
    assert b"501 5.1.7" in writer.out
    assert conn.tx is None


async def test_recipient_with_a_control_character_is_refused_before_any_lookup() -> None:
    conn, writer = make_connection()
    conn.tx = smtpd.Transaction(sender="a@remote.example")
    await conn.rcpt("TO:<x\x01@example.com>")
    assert b"501 5.1.3" in writer.out
    assert conn.tx.recipients == []


async def test_sign_in_answer_longer_than_a_command_is_refused() -> None:
    conn, writer = make_connection(b"A" * 3000 + b"\r\n")
    assert await conn._prompt("VXNlcm5hbWU6") is None
    assert b"501 5.0.0 the sign-in answer is too long" in writer.out


async def test_read_stops_once_the_whole_session_is_over() -> None:
    conn, _ = make_connection(b"NOOP\r\n")
    conn.deadline = asyncio.get_running_loop().time() - 1
    assert await conn._read() is None


async def test_read_works_inside_the_session_limit() -> None:
    conn, _ = make_connection(b"NOOP\r\n")
    conn.deadline = asyncio.get_running_loop().time() + 600
    assert await conn._read() == b"NOOP\r\n"


async def test_one_address_cannot_take_every_connection_slot() -> None:
    server = make_server(
        settings=MailserverSettings(hostname="mx.test.example", max_connections_per_ip=10)
    )
    server.active = {"192.0.2.1": 10}
    reader = asyncio.StreamReader()
    writer = FakeWriter(peer="192.0.2.1")
    await server.handle(reader, as_writer(writer))
    assert b"421 4.7.0 too many connections" in writer.out
    assert server.active == {"192.0.2.1": 10}


async def test_total_connection_limit_applies_to_every_address() -> None:
    server = make_server(
        settings=MailserverSettings(
            hostname="mx.test.example", max_connections=2, max_connections_per_ip=5
        )
    )
    server.active = {"192.0.2.1": 1, "192.0.2.2": 1}
    writer = FakeWriter(peer="192.0.2.3")
    await server.handle(asyncio.StreamReader(), as_writer(writer))
    assert b"421 4.7.0" in writer.out


async def test_implicit_tls_port_does_not_start_without_a_certificate() -> None:
    server = make_server(tls=None)
    with pytest.raises(ValueError):
        await smtpd.listen(server, 0, host="127.0.0.1", implicit_tls=True)


def test_guard_admit_and_release_count_per_address() -> None:
    counts: dict[str, int] = {}
    assert guard.admit(counts, "a", total=3, per_ip=2)
    assert guard.admit(counts, "a", total=3, per_ip=2)
    assert not guard.admit(counts, "a", total=3, per_ip=2)
    assert guard.admit(counts, "b", total=3, per_ip=2)
    assert not guard.admit(counts, "c", total=3, per_ip=2)
    guard.release(counts, "a")
    assert counts == {"a": 1, "b": 1}
    guard.release(counts, "a")
    guard.release(counts, "b")
    assert counts == {}


def test_guard_has_control_allows_plain_names_only() -> None:
    assert not guard.has_control("mail.example.com")
    assert guard.has_control("a b")
    assert guard.has_control("a\r\nb")
    assert guard.has_control("a\x7fb")


async def test_guard_sees_bytes_that_are_already_buffered() -> None:
    reader = asyncio.StreamReader()
    assert guard.has_buffered_input(reader) is False
    reader.feed_data(b"EHLO x\r\n")
    assert guard.has_buffered_input(reader) is True


async def test_port_25_caps_recipients_before_any_lookup() -> None:
    conn, writer = make_connection()
    conn.tx = smtpd.Transaction(
        sender="a@remote.example",
        recipients=[queue.Recipient(f"u{i}@example.com") for i in range(smtpd.MAX_RECIPIENTS)],
    )
    await conn.rcpt("TO:<new@example.com>")
    assert b"452 4.5.3" in writer.out
    assert len(conn.tx.recipients) == smtpd.MAX_RECIPIENTS


async def test_a_failed_connection_logs_only_the_kind_of_error(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    class Boom:
        def __init__(
            self,
            server: smtpd.Server,
            reader: asyncio.StreamReader,
            writer: asyncio.StreamWriter,
            ip: str,
        ) -> None:
            pass

        async def run(self) -> Never:
            raise RuntimeError("the body said secret words")

    monkeypatch.setattr(smtpd, "Connection", Boom)
    await make_server().handle(asyncio.StreamReader(), as_writer(FakeWriter()))
    assert "RuntimeError" in caplog.text
    assert "secret words" not in caplog.text
