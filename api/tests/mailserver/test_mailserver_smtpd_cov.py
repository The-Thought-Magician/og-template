"""The SMTP dialogue of smtpd.py, driven line by line through Connection.run and over real sockets.

Each test says in its name what must hold. Sign-in and the sender and recipient policy of the
signed-in and port 25 paths run against the test database. Delivery itself (submission.accept and
receiving.accept_data) is replaced by a recorder, so a test can see what the dialogue hands over.
"""

import asyncio
import base64
import secrets
import ssl
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import cast

import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import NameOID
from fastapi import FastAPI
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.mailserver import accounts, queue, receiving, smtpd, submission
from app.mailserver.settings_mail import MailserverSettings
from app.mailserver.tables_mail import MailAccount
from tests.mailserver.fakes import FakeLookup, FakeWriter, as_writer, make_tls_context

PASSWORD = "correct horse battery"
WRONG = "not the password at all"
HELLO = "220 mx.test.example ESMTP ready"
EHLO_LINES = [
    "250-mx.test.example",
    "250-SIZE 25000000",
    "250-8BITMIME",
    "250-SMTPUTF8",
    "250-PIPELINING",
    "250-DSN",
    "250-CHUNKING",
    "250 ENHANCEDSTATUSCODES",
]
# A dialogue that has a sender and a recipient on port 25, ready for DATA or BDAT.
PORT25_READY = (
    b"EHLO c.example\r\nMAIL FROM:<a@remote.example>\r\nRCPT TO:<ann@mx.test.example>\r\n"
)
READY_REPLIES = [
    HELLO,
    *EHLO_LINES,
    "250 2.1.0 sender accepted",
    "250 2.1.5 recipient accepted",
]


class RecordingSession:
    """Counts what the dialogue does to a database session."""

    def __init__(self) -> None:
        self.commits = 0
        self.rollbacks = 0

    async def commit(self) -> None:
        self.commits += 1

    async def rollback(self) -> None:
        self.rollbacks += 1


def recording_sessions(made: list[RecordingSession]) -> async_sessionmaker[AsyncSession]:
    @asynccontextmanager
    async def open_session() -> AsyncIterator[RecordingSession]:
        session = RecordingSession()
        made.append(session)
        yield session

    return cast(async_sessionmaker[AsyncSession], open_session)


def settings(**changes: object) -> MailserverSettings:
    # model_validate reads only the values given here, so no .env file leaks in.
    values: dict[str, object] = {"hostname": "mx.test.example"}
    values.update(changes)
    return MailserverSettings.model_validate(values)


def make_server(
    mode: str = smtpd.MODE_MX,
    *,
    sessions: async_sessionmaker[AsyncSession] | None = None,
    tls: ssl.SSLContext | None = None,
    implicit: bool = False,
    **changes: object,
) -> smtpd.Server:
    """A listener whose sessions only count commits, so no database is needed."""
    return smtpd.Server(
        sessions=sessions if sessions is not None else recording_sessions([]),
        settings=settings(**changes),
        lookup=FakeLookup(),
        mode=mode,
        tls_context=tls,
        implicit_tls=implicit,
    )


def make_connection(
    data: bytes = b"", *, server: smtpd.Server | None = None
) -> tuple[smtpd.Connection, FakeWriter]:
    reader = asyncio.StreamReader()
    reader.feed_data(data)
    reader.feed_eof()
    writer = FakeWriter()
    conn = smtpd.Connection(server or make_server(), reader, as_writer(writer), "192.0.2.1")
    return conn, writer


def replies(writer: FakeWriter) -> list[str]:
    return writer.out.decode().split("\r\n")[:-1]


def plain_token(user: str, password: str) -> str:
    return base64.b64encode(f"\0{user}\0{password}".encode()).decode()


def b64(text: str) -> bytes:
    return base64.b64encode(text.encode())


@pytest.fixture
def cert_paths(tmp_path: Path) -> tuple[str, str]:
    """A self-signed certificate for localhost, written to the test's own folder."""
    key = ec.generate_private_key(ec.SECP256R1())
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "localhost")])
    now = datetime.now(UTC)
    cert = (
        x509.CertificateBuilder()
        .subject_name(name)
        .issuer_name(name)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - timedelta(minutes=5))
        .not_valid_after(now + timedelta(days=1))
        .add_extension(x509.SubjectAlternativeName([x509.DNSName("localhost")]), critical=False)
        .sign(key, hashes.SHA256())
    )
    cert_file = tmp_path / "cert.pem"
    key_file = tmp_path / "key.pem"
    cert_file.write_bytes(cert.public_bytes(serialization.Encoding.PEM))
    key_file.write_bytes(
        key.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption(),
        )
    )
    return str(cert_file), str(key_file)


def server_context(paths: tuple[str, str]) -> ssl.SSLContext:
    context = smtpd.make_context(settings(tls_cert_file=paths[0], tls_key_file=paths[1]))
    assert context is not None
    return context


def client_context() -> ssl.SSLContext:
    """A client that accepts the test certificate without checking it."""
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    context.check_hostname = False
    context.verify_mode = ssl.CERT_NONE
    return context


async def read_reply(reader: asyncio.StreamReader) -> list[str]:
    """The lines of one reply. The last line of a reply has a space after its code, not a dash."""
    lines: list[str] = []
    while True:
        text = (await asyncio.wait_for(reader.readline(), 5)).decode().rstrip("\r\n")
        lines.append(text)
        if text[3:4] != "-":
            return lines


def answer_sign_ins(
    monkeypatch: pytest.MonkeyPatch, account: MailAccount | None, seen: list[tuple[str, str]]
) -> None:
    """Replace the password check. It records each sign-in and gives the same answer."""

    async def authenticate(
        session: object, username: str, password: str, now: object, config: object
    ) -> MailAccount | None:
        seen.append((username, password))
        return account

    monkeypatch.setattr(accounts, "authenticate", authenticate)


# ---- the greeting and the command loop ----


async def test_the_session_greets_then_answers_each_command_in_turn() -> None:
    conn, out = make_connection(b"NOOP\r\nQUIT\r\n")
    await conn.run()
    assert replies(out) == [HELLO, "250 2.0.0 ok", "221 2.0.0 goodbye"]


async def test_an_unknown_command_is_refused_and_the_session_goes_on() -> None:
    conn, out = make_connection(b"FOO bar\r\nNOOP\r\n")
    await conn.run()
    assert replies(out) == [HELLO, "500 5.5.1 the command is not known here", "250 2.0.0 ok"]


async def test_the_session_ends_at_the_end_of_input_without_a_reply() -> None:
    conn, out = make_connection(b"")
    await conn.run()
    assert replies(out) == [HELLO]


async def test_a_command_line_over_the_limit_is_refused_and_the_session_closes() -> None:
    conn, out = make_connection(b"NOOP " + b"x" * 2100 + b"\r\nNOOP\r\n")
    await conn.run()
    assert replies(out) == [HELLO, "500 5.5.2 the command line is too long"]


async def test_a_client_that_drops_the_connection_ends_the_session_without_an_error() -> None:
    conn, out = make_connection(b"")
    conn.reader.set_exception(ConnectionResetError())
    await conn.run()
    assert replies(out) == [HELLO]


async def test_a_session_past_its_whole_time_limit_takes_no_more_lines(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # A limit that has already run out when the session starts: no command is answered.
    monkeypatch.setattr(smtpd, "SESSION_SECONDS", -1)
    conn, out = make_connection(b"NOOP\r\n")
    await conn.run()
    assert replies(out) == [HELLO]


async def test_a_client_silent_during_sign_in_is_dropped_after_one_idle_wait(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # The line wait is five minutes. A client that stops in the middle of sign-in gets that one
    # wait, and the session then ends, instead of a second wait on the next line.
    monkeypatch.setattr(smtpd, "TIMEOUT", 0.01)
    reader = asyncio.StreamReader()
    reader.feed_data(b"AUTH PLAIN\r\n")
    out = FakeWriter()
    server = make_server(smtpd.MODE_SUBMISSION, implicit=True)
    conn = smtpd.Connection(server, reader, as_writer(out), "192.0.2.1")
    waits = 0
    original = reader.readline

    async def counted() -> bytes:
        nonlocal waits
        waits += 1
        return await original()

    monkeypatch.setattr(reader, "readline", counted)
    await conn.run()
    assert replies(out) == [HELLO, "334 "]
    assert waits == 2


# ---- EHLO and HELO ----


async def test_ehlo_lists_the_extensions_a_plain_port_25_offers() -> None:
    conn, out = make_connection(b"EHLO client.example\r\n")
    await conn.run()
    assert replies(out) == [HELLO, *EHLO_LINES]


async def test_starttls_is_offered_before_tls_only_when_a_certificate_is_set() -> None:
    conn, out = make_connection(
        b"EHLO client.example\r\n", server=make_server(tls=make_tls_context())
    )
    await conn.run()
    assert replies(out)[1:] == [*EHLO_LINES[:-1], "250-ENHANCEDSTATUSCODES", "250 STARTTLS"]


async def test_auth_is_offered_only_on_a_submission_port_that_already_has_tls() -> None:
    server = make_server(smtpd.MODE_SUBMISSION, tls=make_tls_context(), implicit=True)
    conn, out = make_connection(b"EHLO client.example\r\n", server=server)
    await conn.run()
    assert replies(out)[1:] == [*EHLO_LINES[:-1], "250-ENHANCEDSTATUSCODES", "250 AUTH PLAIN LOGIN"]


async def test_a_submission_port_without_tls_offers_starttls_but_no_sign_in() -> None:
    server = make_server(smtpd.MODE_SUBMISSION, tls=make_tls_context())
    conn, out = make_connection(b"EHLO client.example\r\n", server=server)
    await conn.run()
    assert replies(out)[-1] == "250 STARTTLS"
    assert not any("AUTH" in line for line in replies(out))


async def test_helo_answers_with_the_host_name_and_keeps_the_name() -> None:
    conn, out = make_connection(b"HELO client.example\r\n")
    await conn.run()
    assert replies(out) == [HELLO, "250 mx.test.example"]
    assert conn.helo == "client.example"


@pytest.mark.parametrize("line", [b"EHLO\r\n", b"EHLO " + b"a" * 256 + b"\r\n", b"EHLO a\x01b\r\n"])
async def test_a_name_that_is_missing_too_long_or_has_a_control_character_is_refused(
    line: bytes,
) -> None:
    conn, out = make_connection(line)
    await conn.run()
    assert replies(out)[1] == "501 5.5.4 the name is missing or too long"
    assert conn.helo == ""


# ---- STARTTLS ----


async def test_starttls_without_a_certificate_is_not_available() -> None:
    conn, out = make_connection(b"STARTTLS\r\n")
    await conn.run()
    assert replies(out) == [HELLO, "454 4.7.0 TLS is not available now"]


async def test_starttls_with_an_argument_or_after_tls_is_refused_with_503() -> None:
    conn, out = make_connection(b"STARTTLS now\r\n", server=make_server(tls=make_tls_context()))
    await conn.run()
    assert replies(out)[1] == "503 4.7.0 TLS is not available now"
    conn, out = make_connection(
        b"STARTTLS\r\n", server=make_server(tls=make_tls_context(), implicit=True)
    )
    await conn.run()
    assert replies(out)[1] == "503 4.7.0 TLS is not available now"


class FailingTls(FakeWriter):
    async def start_tls(self, context: ssl.SSLContext) -> None:
        raise ssl.SSLError("handshake refused")


async def test_a_failed_tls_handshake_ends_the_session_and_keeps_no_state() -> None:
    server = make_server(tls=make_tls_context())
    reader = asyncio.StreamReader()
    reader.feed_data(b"STARTTLS\r\n")
    reader.feed_eof()
    writer = FailingTls()
    conn = smtpd.Connection(server, reader, as_writer(writer), "192.0.2.1")
    await conn.run()
    assert replies(writer) == [HELLO, "220 2.0.0 ready to start TLS"]
    assert conn.tls is False


async def test_starttls_over_a_real_socket_resets_the_session_and_then_offers_sign_in(
    cert_paths: tuple[str, str],
) -> None:
    server = make_server(smtpd.MODE_SUBMISSION, tls=server_context(cert_paths))
    listener = await smtpd.listen(server, 0, host="127.0.0.1")
    port = listener.sockets[0].getsockname()[1]
    reader, writer = await asyncio.open_connection("127.0.0.1", port)
    try:
        assert await read_reply(reader) == [HELLO]
        writer.write(b"EHLO c.example\r\n")
        await writer.drain()
        before = await read_reply(reader)
        assert before[-1] == "250 STARTTLS"
        assert not any("AUTH" in line for line in before)
        writer.write(b"STARTTLS\r\n")
        await writer.drain()
        assert await read_reply(reader) == ["220 2.0.0 ready to start TLS"]
        await writer.start_tls(client_context())
        writer.write(b"EHLO c.example\r\n")
        await writer.drain()
        after = await read_reply(reader)
        assert "250 AUTH PLAIN LOGIN" in after
        assert not any("STARTTLS" in line for line in after)
        writer.write(b"QUIT\r\n")
        await writer.drain()
        assert await read_reply(reader) == ["221 2.0.0 goodbye"]
    finally:
        writer.close()
        listener.close()
        await listener.wait_closed()


def test_make_context_loads_the_certificate_and_refuses_tls_below_1_2(
    cert_paths: tuple[str, str],
) -> None:
    context = server_context(cert_paths)
    assert isinstance(context, ssl.SSLContext)
    assert context.minimum_version == ssl.TLSVersion.TLSv1_2


# ---- AUTH ----


async def test_auth_needs_tls_on_a_submission_port() -> None:
    conn, out = make_connection(b"AUTH PLAIN\r\n")
    await conn.run()
    assert replies(out)[1] == "503 5.5.1 authentication needs TLS on a submission port"
    conn, out = make_connection(
        b"AUTH PLAIN\r\n", server=make_server(smtpd.MODE_SUBMISSION, tls=make_tls_context())
    )
    await conn.run()
    assert replies(out)[1] == "503 5.5.1 authentication needs TLS on a submission port"


async def test_plain_with_the_sign_in_on_the_first_line_signs_in(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    seen: list[tuple[str, str]] = []
    account = MailAccount()
    answer_sign_ins(monkeypatch, account, seen)
    server = make_server(smtpd.MODE_SUBMISSION, implicit=True, sessions=recording_sessions([]))
    conn, out = make_connection(
        f"AUTH PLAIN {plain_token('ann@x.example', PASSWORD)}\r\n".encode(), server=server
    )
    await conn.run()
    assert replies(out) == [HELLO, "235 2.7.0 signed in"]
    assert seen == [("ann@x.example", PASSWORD)]
    assert conn.account is account


async def test_plain_with_the_token_on_the_next_line_is_read_after_a_challenge(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    seen: list[tuple[str, str]] = []
    answer_sign_ins(monkeypatch, MailAccount(), seen)
    server = make_server(smtpd.MODE_SUBMISSION, implicit=True, sessions=recording_sessions([]))
    token = plain_token("ann@x.example", PASSWORD)
    conn, out = make_connection(f"AUTH PLAIN\r\n{token}\r\n".encode(), server=server)
    await conn.run()
    assert replies(out) == [HELLO, "334 ", "235 2.7.0 signed in"]
    assert seen == [("ann@x.example", PASSWORD)]


async def test_plain_cancelled_with_a_star_gets_a_refusal_and_the_session_goes_on() -> None:
    server = make_server(smtpd.MODE_SUBMISSION, implicit=True)
    conn, out = make_connection(b"AUTH PLAIN\r\n*\r\nNOOP\r\n", server=server)
    await conn.run()
    assert replies(out) == [HELLO, "334 ", "501 5.0.0 sign-in cancelled", "250 2.0.0 ok"]
    assert conn.account is None


async def test_a_sign_in_answer_over_the_limit_is_refused_and_the_session_goes_on() -> None:
    server = make_server(smtpd.MODE_SUBMISSION, implicit=True)
    conn, out = make_connection(b"AUTH PLAIN\r\n" + b"A" * 2100 + b"\r\nNOOP\r\n", server=server)
    await conn.run()
    assert replies(out) == [
        HELLO,
        "334 ",
        "501 5.0.0 the sign-in answer is too long",
        "250 2.0.0 ok",
    ]


async def test_a_client_that_ends_during_a_challenge_ends_the_session() -> None:
    server = make_server(smtpd.MODE_SUBMISSION, implicit=True)
    conn, out = make_connection(b"AUTH PLAIN\r\n", server=server)
    await conn.run()
    assert replies(out) == [HELLO, "334 "]
    assert conn.account is None


async def test_plain_with_bad_base64_is_refused() -> None:
    server = make_server(smtpd.MODE_SUBMISSION, implicit=True)
    conn, out = make_connection(b"AUTH PLAIN !!!\r\n", server=server)
    await conn.run()
    assert replies(out)[1] == "501 5.5.2 the sign-in data is not valid"


@pytest.mark.parametrize("decoded", [b"a\x00b", b"x\x00y\x00z"])
async def test_plain_with_the_wrong_number_of_parts_or_another_authzid_is_refused(
    decoded: bytes,
) -> None:
    server = make_server(smtpd.MODE_SUBMISSION, implicit=True)
    token = base64.b64encode(decoded).decode()
    conn, out = make_connection(f"AUTH PLAIN {token}\r\n".encode(), server=server)
    await conn.run()
    assert replies(out)[1] == "501 5.5.2 the sign-in data is not valid"


async def test_login_asks_for_the_user_name_then_the_password(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    seen: list[tuple[str, str]] = []
    answer_sign_ins(monkeypatch, MailAccount(), seen)
    server = make_server(smtpd.MODE_SUBMISSION, implicit=True, sessions=recording_sessions([]))
    data = b"AUTH LOGIN\r\n" + b64("ann@x.example") + b"\r\n" + b64(PASSWORD) + b"\r\n"
    conn, out = make_connection(data, server=server)
    await conn.run()
    assert replies(out) == [HELLO, "334 VXNlcm5hbWU6", "334 UGFzc3dvcmQ6", "235 2.7.0 signed in"]
    assert seen == [("ann@x.example", PASSWORD)]


async def test_login_with_the_user_name_on_the_first_line_asks_only_for_the_password(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    seen: list[tuple[str, str]] = []
    answer_sign_ins(monkeypatch, MailAccount(), seen)
    server = make_server(smtpd.MODE_SUBMISSION, implicit=True, sessions=recording_sessions([]))
    data = b"AUTH LOGIN " + b64("ann@x.example") + b"\r\n" + b64(PASSWORD) + b"\r\n"
    conn, out = make_connection(data, server=server)
    await conn.run()
    assert replies(out) == [HELLO, "334 UGFzc3dvcmQ6", "235 2.7.0 signed in"]
    assert seen == [("ann@x.example", PASSWORD)]


@pytest.mark.parametrize(
    ("data", "prompts"),
    [
        (b"AUTH LOGIN\r\n*\r\nNOOP\r\n", ["334 VXNlcm5hbWU6"]),
        (b"AUTH LOGIN " + b64("ann@x.example") + b"\r\n*\r\nNOOP\r\n", ["334 UGFzc3dvcmQ6"]),
    ],
)
async def test_login_cancelled_at_either_prompt_goes_on_with_the_next_command(
    data: bytes, prompts: list[str]
) -> None:
    server = make_server(smtpd.MODE_SUBMISSION, implicit=True)
    conn, out = make_connection(data, server=server)
    await conn.run()
    assert replies(out) == [HELLO, *prompts, "501 5.0.0 sign-in cancelled", "250 2.0.0 ok"]


async def test_login_with_bad_base64_in_the_user_name_is_refused_after_the_password_prompt() -> (
    None
):
    server = make_server(smtpd.MODE_SUBMISSION, implicit=True)
    conn, out = make_connection(b"AUTH LOGIN !!!\r\n" + b64(PASSWORD) + b"\r\n", server=server)
    await conn.run()
    assert replies(out) == [HELLO, "334 UGFzc3dvcmQ6", "501 5.5.2 the sign-in data is not valid"]


async def test_an_unknown_sign_in_method_is_refused_with_504() -> None:
    server = make_server(smtpd.MODE_SUBMISSION, implicit=True)
    conn, out = make_connection(b"AUTH CRAM-MD5\r\n", server=server)
    await conn.run()
    assert replies(out)[1] == "504 5.5.4 that authentication method is not supported"


async def test_a_third_failed_sign_in_closes_the_session(monkeypatch: pytest.MonkeyPatch) -> None:
    answer_sign_ins(monkeypatch, None, [])
    token = plain_token("ann@x.example", "wrong password here")
    data = (f"AUTH PLAIN {token}\r\n" * 3).encode() + b"NOOP\r\n"
    server = make_server(smtpd.MODE_SUBMISSION, implicit=True, sessions=recording_sessions([]))
    conn, out = make_connection(data, server=server)
    await conn.run()
    assert replies(out) == [HELLO] + ["535 5.7.8 the user name or password is wrong"] * 3
    assert conn.failed_logins == 3


async def test_a_second_failed_sign_in_keeps_the_session_open(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    answer_sign_ins(monkeypatch, None, [])
    token = plain_token("ann@x.example", "wrong password here")
    data = (f"AUTH PLAIN {token}\r\n" * 2).encode() + b"NOOP\r\n"
    server = make_server(smtpd.MODE_SUBMISSION, implicit=True, sessions=recording_sessions([]))
    conn, out = make_connection(data, server=server)
    await conn.run()
    assert replies(out) == [
        HELLO,
        "535 5.7.8 the user name or password is wrong",
        "535 5.7.8 the user name or password is wrong",
        "250 2.0.0 ok",
    ]


# ---- MAIL ----


async def test_mail_before_hello_is_refused() -> None:
    conn, out = make_connection(b"MAIL FROM:<a@remote.example>\r\n")
    await conn.run()
    assert replies(out)[1] == "503 5.5.1 say hello first"


async def test_a_second_mail_before_the_message_ends_is_refused() -> None:
    conn, out = make_connection(b"MAIL FROM:<b@remote.example>\r\n")
    conn.helo = "client.example"
    conn.tx = smtpd.Transaction(sender="a@remote.example")
    await conn.run()
    assert replies(out)[1] == "503 5.5.1 a sender is already given"


async def test_a_submission_mail_needs_a_sign_in_first() -> None:
    server = make_server(smtpd.MODE_SUBMISSION, implicit=True)
    conn, out = make_connection(b"HELO c\r\nMAIL FROM:<a@x.example>\r\n", server=server)
    await conn.run()
    assert replies(out)[2] == "530 5.7.0 sign in first"


@pytest.mark.parametrize("line", [b"MAIL TO:<a@remote.example>\r\n", b"MAIL FROM a@remote\r\n"])
async def test_mail_without_a_from_path_is_refused(line: bytes) -> None:
    conn, out = make_connection(b"HELO c\r\n" + line)
    await conn.run()
    assert replies(out)[2] == "501 5.5.4 use MAIL FROM:<address>"


async def test_the_null_sender_of_a_bounce_is_accepted_and_kept_empty() -> None:
    conn, out = make_connection(b"HELO c\r\nMAIL FROM:<>\r\n")
    await conn.run()
    assert replies(out)[2] == "250 2.1.0 sender accepted"
    assert conn.tx is not None and conn.tx.sender == ""


async def test_mail_keeps_the_dsn_return_and_envelope_id_with_the_return_in_capitals() -> None:
    conn, out = make_connection(b"HELO c\r\nMAIL FROM:<a@remote.example> RET=hdrs ENVID=Q1\r\n")
    await conn.run()
    assert replies(out)[2] == "250 2.1.0 sender accepted"
    assert conn.tx is not None
    assert (conn.tx.ret, conn.tx.envid) == ("HDRS", "Q1")


async def test_mail_keywords_are_not_case_sensitive() -> None:
    conn, out = make_connection(b"HELO c\r\nMAIL FROM:<a@remote.example> BODY=8bitmime\r\n")
    await conn.run()
    assert replies(out)[2] == "250 2.1.0 sender accepted"


async def test_mail_with_a_size_over_the_limit_is_refused_with_552() -> None:
    conn, out = make_connection(
        b"HELO c\r\nMAIL FROM:<a@remote.example> SIZE=5000\r\n",
        server=make_server(max_message_bytes=1000),
    )
    await conn.run()
    assert replies(out)[2] == "552 5.3.4 the message is larger than this server allows"
    assert conn.tx is None


async def test_mail_with_an_unsupported_return_or_body_type_is_refused_with_555() -> None:
    conn, out = make_connection(b"HELO c\r\nMAIL FROM:<a@remote.example> RET=HEADERS\r\n")
    await conn.run()
    assert replies(out)[2] == "555 5.5.4 that parameter is not supported"
    conn, out = make_connection(b"HELO c\r\nMAIL FROM:<a@remote.example> BODY=BINARY\r\n")
    await conn.run()
    assert replies(out)[2] == "555 5.5.4 that parameter is not supported"


async def test_a_sender_without_a_domain_is_refused() -> None:
    conn, out = make_connection(b"HELO c\r\nMAIL FROM:<nobody>\r\n")
    await conn.run()
    assert replies(out)[2] == "501 5.1.7 the sender address is not valid"


# ---- RCPT ----


async def test_rcpt_before_mail_is_refused() -> None:
    conn, out = make_connection(b"RCPT TO:<ann@mx.test.example>\r\n")
    await conn.run()
    assert replies(out)[1] == "503 5.5.1 give the sender first"


@pytest.mark.parametrize("line", [b"RCPT TO:\r\n", b"RCPT TO:<>\r\n"])
async def test_rcpt_without_an_address_is_refused(line: bytes) -> None:
    conn, out = make_connection(b"HELO c\r\nMAIL FROM:<a@remote.example>\r\n" + line)
    await conn.run()
    assert replies(out)[3] == "501 5.1.3 use RCPT TO:<address>"


async def test_port_25_refuses_a_recipient_with_parameters() -> None:
    conn, out = make_connection(
        b"HELO c\r\nMAIL FROM:<a@remote.example>\r\n"
        b"RCPT TO:<ann@mx.test.example> NOTIFY=SUCCESS\r\n"
    )
    await conn.run()
    assert replies(out)[3] == "555 5.5.4 that parameter is not supported"
    assert conn.tx is not None and conn.tx.recipients == []


async def test_port_25_accepts_a_recipient_the_policy_allows(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def allowed(*args: object, **kwargs: object) -> None:
        return None

    monkeypatch.setattr(receiving, "check_recipient", allowed)
    conn, out = make_connection(
        b"HELO c\r\nMAIL FROM:<a@remote.example>\r\nRCPT TO:<ann@mx.test.example>\r\n"
    )
    await conn.run()
    assert replies(out)[3] == "250 2.1.5 recipient accepted"
    assert conn.tx is not None
    assert conn.tx.recipients == [queue.Recipient("ann@mx.test.example")]


def submission_envelope(
    data: bytes, recipients: list[queue.Recipient] | None = None
) -> tuple[smtpd.Connection, FakeWriter]:
    """A signed-in-free submission listener with a sender already given, so RCPT lines can run."""
    conn, out = make_connection(data, server=make_server(smtpd.MODE_SUBMISSION, implicit=True))
    conn.tx = smtpd.Transaction(sender="a@x.example", recipients=recipients or [])
    return conn, out


async def test_submission_refuses_an_address_that_is_not_valid() -> None:
    conn, out = submission_envelope(b"RCPT TO:<nodomain>\r\n")
    await conn.run()
    assert replies(out)[1] == "501 5.1.3 the address is not valid"


async def test_submission_refuses_a_parameter_it_does_not_know() -> None:
    conn, out = submission_envelope(b"RCPT TO:<bob@remote.example> FOO=1\r\n")
    await conn.run()
    assert replies(out)[1] == "555 5.5.4 that parameter is not supported"
    assert conn.tx is not None and conn.tx.recipients == []


@pytest.mark.parametrize("notify", ["NOTIFY=NEVER,SUCCESS", "NOTIFY"])
async def test_submission_refuses_a_notify_value_that_is_not_valid(notify: str) -> None:
    conn, out = submission_envelope(f"RCPT TO:<bob@remote.example> {notify}\r\n".encode())
    await conn.run()
    assert replies(out)[1] == "555 5.5.4 the NOTIFY value is not known"


async def test_submission_keeps_the_notify_choice_and_the_original_recipient() -> None:
    conn, out = submission_envelope(
        b"RCPT TO:<ann@remote.example> NOTIFY=SUCCESS,FAILURE ORCPT=rfc822;ann@remote.example\r\n"
    )
    await conn.run()
    assert replies(out)[1] == "250 2.1.5 recipient accepted"
    assert conn.tx is not None
    assert conn.tx.recipients == [
        queue.Recipient("ann@remote.example", "FAILURE,SUCCESS", "rfc822;ann@remote.example")
    ]


async def test_submission_refuses_the_recipient_past_the_cap_with_452() -> None:
    full = [queue.Recipient(f"u{i}@remote.example") for i in range(submission.MAX_RECIPIENTS)]
    conn, out = submission_envelope(b"RCPT TO:<one-more@remote.example>\r\n", full)
    await conn.run()
    assert replies(out)[1] == "452 4.5.3 too many recipients in this message"
    assert conn.tx is not None and len(conn.tx.recipients) == submission.MAX_RECIPIENTS


# ---- DATA, BDAT and the hand-over to delivery ----


@pytest.fixture
def accepting_recipients(monkeypatch: pytest.MonkeyPatch) -> None:
    """Port 25 accepts every recipient, so a test of DATA or BDAT does not reach the database."""

    async def allowed(*args: object, **kwargs: object) -> None:
        return None

    monkeypatch.setattr(receiving, "check_recipient", allowed)


def record_port25_delivery(
    monkeypatch: pytest.MonkeyPatch,
    seen: list[tuple[receiving.Envelope, bytes]],
    reply: receiving.Reply,
) -> None:
    async def check(*args: object, **kwargs: object) -> None:
        return None

    async def accept(
        session: object,
        config: object,
        lookup: object,
        envelope: receiving.Envelope,
        raw: bytes,
        now: object,
    ) -> receiving.Reply:
        seen.append((envelope, raw))
        return reply

    monkeypatch.setattr(receiving, "check_recipient", check)
    monkeypatch.setattr(receiving, "accept_data", accept)


async def test_data_is_handed_over_with_dots_undone_and_then_committed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    seen: list[tuple[receiving.Envelope, bytes]] = []
    record_port25_delivery(monkeypatch, seen, receiving.Reply(250, "2.0.0 stored"))
    made: list[RecordingSession] = []
    server = make_server(sessions=recording_sessions(made))
    conn, out = make_connection(
        PORT25_READY + b"DATA\r\nSubject: hi\r\n..dot\r\n.\r\nQUIT\r\n", server=server
    )
    await conn.run()
    assert replies(out) == [
        *READY_REPLIES,
        "354 end data with <CRLF>.<CRLF>",
        "250 2.0.0 stored",
        "221 2.0.0 goodbye",
    ]
    envelope, raw = seen[0]
    assert raw == b"Subject: hi\r\n.dot\r\n"
    assert envelope.sender == "a@remote.example"
    assert envelope.recipients == ("ann@mx.test.example",)
    assert envelope.helo == "c.example"
    assert (made[-1].commits, made[-1].rollbacks) == (1, 0)


async def test_a_message_the_policy_refuses_is_rolled_back_and_the_refusal_is_sent(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    seen: list[tuple[receiving.Envelope, bytes]] = []
    record_port25_delivery(monkeypatch, seen, receiving.Reply(554, "5.7.1 refused"))
    made: list[RecordingSession] = []
    conn, out = make_connection(
        PORT25_READY + b"DATA\r\nhi\r\n.\r\n", server=make_server(sessions=recording_sessions(made))
    )
    await conn.run()
    assert replies(out)[-1] == "554 5.7.1 refused"
    assert (made[-1].commits, made[-1].rollbacks) == (0, 1)


async def test_a_message_cut_short_by_the_client_is_not_handed_over(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    seen: list[tuple[receiving.Envelope, bytes]] = []
    record_port25_delivery(monkeypatch, seen, receiving.Reply(250, "2.0.0 stored"))
    conn, out = make_connection(PORT25_READY + b"DATA\r\nSubject: never ends\r\n")
    await conn.run()
    assert replies(out)[-1] == "354 end data with <CRLF>.<CRLF>"
    assert seen == []


async def test_a_message_over_the_size_limit_is_refused_and_not_kept_and_the_session_goes_on(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    seen: list[tuple[receiving.Envelope, bytes]] = []
    record_port25_delivery(monkeypatch, seen, receiving.Reply(250, "2.0.0 stored"))
    server = make_server(max_message_bytes=50)
    conn, out = make_connection(
        PORT25_READY + b"DATA\r\n" + b"x" * 60 + b"\r\n.\r\nRSET\r\n", server=server
    )
    await conn.run()
    assert replies(out)[-2:] == [
        "552 5.3.4 the message is larger than this server allows",
        "250 2.0.0 reset",
    ]
    assert seen == []


async def test_data_without_a_recipient_or_with_an_argument_is_refused(
    accepting_recipients: None,
) -> None:
    conn, out = make_connection(b"DATA\r\n")
    await conn.run()
    assert replies(out)[1] == "503 5.5.1 give a sender and a recipient first"
    conn, out = make_connection(PORT25_READY + b"DATA now\r\n")
    await conn.run()
    assert replies(out)[-1] == "503 5.5.1 give a sender and a recipient first"


async def test_bdat_chunks_are_joined_and_handed_over_at_the_last_one(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    seen: list[tuple[receiving.Envelope, bytes]] = []
    record_port25_delivery(monkeypatch, seen, receiving.Reply(250, "2.0.0 stored"))
    conn, out = make_connection(
        PORT25_READY + b"BDAT 5\r\nHello" + b"BDAT 6 LAST\r\nWorld!" + b"QUIT\r\n"
    )
    await conn.run()
    assert replies(out)[-3:] == [
        "250 2.0.0 5 bytes received",
        "250 2.0.0 stored",
        "221 2.0.0 goodbye",
    ]
    assert seen[0][1] == b"HelloWorld!"


@pytest.mark.parametrize("line", [b"BDAT\r\n", b"BDAT LAST\r\n"])
async def test_bdat_without_a_size_ends_the_session(
    line: bytes, accepting_recipients: None
) -> None:
    conn, out = make_connection(PORT25_READY + line + b"NOOP\r\n")
    await conn.run()
    assert replies(out)[-1] == "501 5.5.4 BDAT needs a size"


async def test_bdat_before_a_recipient_is_refused() -> None:
    conn, out = make_connection(b"BDAT 5\r\n")
    await conn.run()
    assert replies(out)[1] == "503 5.5.1 give a sender and a recipient first"


async def test_bdat_over_the_size_limit_is_refused_and_ends_the_session(
    accepting_recipients: None,
) -> None:
    conn, out = make_connection(
        PORT25_READY + b"BDAT 500\r\n", server=make_server(max_message_bytes=50)
    )
    await conn.run()
    assert replies(out)[-1] == "552 5.3.4 the message is larger than this server allows"


async def test_a_bdat_chunk_cut_short_by_the_client_ends_the_session(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    seen: list[tuple[receiving.Envelope, bytes]] = []
    record_port25_delivery(monkeypatch, seen, receiving.Reply(250, "2.0.0 stored"))
    conn, out = make_connection(PORT25_READY + b"BDAT 10\r\nabc")
    await conn.run()
    assert replies(out)[-1] == "250 2.1.5 recipient accepted"
    assert seen == []


async def test_a_bdat_chunk_that_never_arrives_times_out_and_ends_the_session(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(smtpd, "TIMEOUT", 0.01)
    seen: list[tuple[receiving.Envelope, bytes]] = []
    record_port25_delivery(monkeypatch, seen, receiving.Reply(250, "2.0.0 stored"))
    reader = asyncio.StreamReader()
    reader.feed_data(PORT25_READY + b"BDAT 10\r\n")
    out = FakeWriter()
    conn = smtpd.Connection(make_server(), reader, as_writer(out), "192.0.2.1")
    await conn.run()
    assert replies(out)[-1] == "250 2.1.5 recipient accepted"
    assert seen == []


async def test_rset_forgets_the_envelope_and_vrfy_and_help_answer_without_a_lookup() -> None:
    conn, out = make_connection(
        b"HELO c\r\nMAIL FROM:<a@remote.example>\r\nRSET\r\nVRFY ann\r\nHELP\r\n"
    )
    await conn.run()
    assert conn.tx is None
    assert replies(out)[3:] == [
        "250 2.0.0 reset",
        "252 2.1.5 cannot verify addresses, but will try to deliver",
        "214 2.0.0 see RFC 5321",
    ]


# ---- the listeners, the connection slots and the logging ----


async def test_a_listener_answers_a_client_over_a_real_socket() -> None:
    listener = await smtpd.listen(make_server(), 0, host="127.0.0.1")
    port = listener.sockets[0].getsockname()[1]
    reader, writer = await asyncio.open_connection("127.0.0.1", port)
    try:
        assert await read_reply(reader) == [HELLO]
        writer.write(b"NOOP\r\nQUIT\r\n")
        await writer.drain()
        assert await read_reply(reader) == ["250 2.0.0 ok"]
        assert await read_reply(reader) == ["221 2.0.0 goodbye"]
    finally:
        writer.close()
        listener.close()
        await listener.wait_closed()


async def test_a_port_465_listener_starts_the_session_in_tls(cert_paths: tuple[str, str]) -> None:
    server = make_server(smtpd.MODE_SUBMISSION, tls=server_context(cert_paths), implicit=True)
    listener = await smtpd.listen(server, 0, host="127.0.0.1", implicit_tls=True)
    port = listener.sockets[0].getsockname()[1]
    reader, writer = await asyncio.open_connection("127.0.0.1", port, ssl=client_context())
    try:
        assert await read_reply(reader) == [HELLO]
        writer.write(b"EHLO c.example\r\n")
        await writer.drain()
        after = await read_reply(reader)
        assert "250 AUTH PLAIN LOGIN" in after
        assert not any("STARTTLS" in line for line in after)
    finally:
        writer.close()
        listener.close()
        await listener.wait_closed()


async def test_a_connection_past_the_total_limit_is_sent_421_and_closed() -> None:
    server = make_server(max_connections=1)
    server.active["198.51.100.7"] = 1
    out = FakeWriter()
    await server.handle(asyncio.StreamReader(), as_writer(out))
    assert out.out == b"421 4.7.0 too many connections, try again later\r\n"
    assert server.active == {"198.51.100.7": 1}


async def test_a_client_that_resets_the_connection_is_not_logged_as_an_error(
    caplog: pytest.LogCaptureFixture,
) -> None:
    class ResetWriter(FakeWriter):
        async def drain(self) -> None:
            raise ConnectionResetError()

    reader = asyncio.StreamReader()
    reader.feed_data(b"NOOP\r\n")
    server = make_server()
    await server.handle(reader, as_writer(ResetWriter()))
    assert "mail connection failed" not in caplog.text
    assert server.active == {}


async def test_a_client_with_no_address_gets_a_session_and_gives_back_its_slot() -> None:
    class NoAddress(FakeWriter):
        def get_extra_info(self, name: str) -> None:
            return None

    out = NoAddress()
    server = make_server()
    reader = asyncio.StreamReader()
    reader.feed_data(b"QUIT\r\n")
    await server.handle(reader, as_writer(out))
    assert replies(out) == [HELLO, "221 2.0.0 goodbye"]
    assert server.active == {}


# ---- sign-in and the sender and recipient policy, against the test database ----


async def _mailbox(app: FastAPI) -> str:
    domain = f"{secrets.token_hex(4)}.example"
    async with app.state.sessions() as session:
        await accounts.add_domain(session, domain)
        await accounts.create_account(session, f"ann@{domain}", PASSWORD, settings())
        await session.commit()
    return domain


def db_server(app: FastAPI, mode: str = smtpd.MODE_SUBMISSION) -> smtpd.Server:
    return smtpd.Server(
        sessions=app.state.sessions,
        settings=settings(max_failed_logins=10),
        lookup=FakeLookup(),
        mode=mode,
        tls_context=None,
        implicit_tls=mode == smtpd.MODE_SUBMISSION,
    )


async def test_sign_in_with_the_mailbox_password_is_accepted(app: FastAPI) -> None:
    domain = await _mailbox(app)
    conn, out = make_connection(
        f"AUTH PLAIN {plain_token(f'ann@{domain}', PASSWORD)}\r\n".encode(),
        server=db_server(app),
    )
    await conn.run()
    assert replies(out) == [HELLO, "235 2.7.0 signed in"]
    assert conn.account is not None and conn.account.local_part == "ann"


async def test_sign_in_with_a_wrong_password_is_refused_and_counted(app: FastAPI) -> None:
    domain = await _mailbox(app)
    conn, out = make_connection(
        f"AUTH PLAIN {plain_token(f'ann@{domain}', WRONG)}\r\nNOOP\r\n".encode(),
        server=db_server(app),
    )
    await conn.run()
    assert replies(out) == [HELLO, "535 5.7.8 the user name or password is wrong", "250 2.0.0 ok"]
    assert conn.failed_logins == 1
    assert conn.account is None


async def test_a_second_sign_in_on_the_same_connection_is_refused(app: FastAPI) -> None:
    domain = await _mailbox(app)
    token = plain_token(f"ann@{domain}", PASSWORD)
    conn, out = make_connection(
        f"AUTH PLAIN {token}\r\nAUTH PLAIN {token}\r\n".encode(), server=db_server(app)
    )
    await conn.run()
    assert replies(out)[1:] == ["235 2.7.0 signed in", "503 5.5.1 already signed in"]


async def test_a_signed_in_client_may_send_only_as_its_own_address(app: FastAPI) -> None:
    domain = await _mailbox(app)
    token = plain_token(f"ann@{domain}", PASSWORD)
    data = (
        f"AUTH PLAIN {token}\r\nHELO c.example\r\n"
        f"MAIL FROM:<ann@other.example>\r\n"
        f"MAIL FROM:<ann@{domain}>\r\n"
    ).encode()
    conn, out = make_connection(data, server=db_server(app))
    await conn.run()
    assert replies(out)[3:] == [
        "553 5.7.1 you may not send mail as that address",
        "250 2.1.0 sender accepted",
    ]
    assert conn.tx is not None and conn.tx.sender == f"ann@{domain}"


async def test_port_25_refuses_a_domain_this_server_does_not_serve(app: FastAPI) -> None:
    conn, out = make_connection(
        b"HELO c\r\nMAIL FROM:<a@remote.example>\r\nRCPT TO:<ann@not-served.example>\r\n",
        server=db_server(app, smtpd.MODE_MX),
    )
    await conn.run()
    assert replies(out)[3] == (
        "554 5.7.1 relaying is not allowed: this server takes mail only for its own addresses"
    )


async def test_port_25_refuses_an_unknown_user_on_a_served_domain(app: FastAPI) -> None:
    domain = await _mailbox(app)
    conn, out = make_connection(
        f"HELO c\r\nMAIL FROM:<a@remote.example>\r\nRCPT TO:<nobody@{domain}>\r\n".encode(),
        server=db_server(app, smtpd.MODE_MX),
    )
    await conn.run()
    assert replies(out)[3] == "550 5.1.1 no such user here"


async def test_a_bdat_size_with_a_superscript_digit_is_refused_and_does_not_crash(
    accepting_recipients: None,
) -> None:
    # "²" passes str.isdigit but int() rejects it, so it must be a refusal, not an error.
    conn, out = make_connection(PORT25_READY + "BDAT ²\r\n".encode())
    await conn.run()
    assert replies(out)[-1] == "501 5.5.4 BDAT needs a size"


async def test_a_size_parameter_with_a_superscript_digit_is_ignored_and_does_not_crash() -> None:
    conn, out = make_connection("HELO c\r\nMAIL FROM:<a@remote.example> SIZE=²\r\n".encode())
    await conn.run()
    assert replies(out)[2] == "250 2.1.0 sender accepted"


def record_submission(
    monkeypatch: pytest.MonkeyPatch,
    seen: list[tuple[submission.Request, bytes]],
    reply: submission.Reply,
) -> None:
    async def check_sender(*args: object, **kwargs: object) -> None:
        return None

    async def accept(
        session: object,
        config: object,
        account: object,
        request: submission.Request,
        raw: bytes,
        now: object,
    ) -> submission.Reply:
        seen.append((request, raw))
        return reply

    monkeypatch.setattr(submission, "check_sender", check_sender)
    monkeypatch.setattr(submission, "accept", accept)


async def test_a_signed_in_clients_message_goes_to_submission_with_its_envelope(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    seen: list[tuple[submission.Request, bytes]] = []
    record_submission(monkeypatch, seen, submission.Reply(250, "2.0.0 queued"))
    made: list[RecordingSession] = []
    server = make_server(smtpd.MODE_SUBMISSION, implicit=True, sessions=recording_sessions(made))
    conn, out = make_connection(
        b"EHLO c.example\r\nMAIL FROM:<ann@x.example> RET=HDRS ENVID=E1\r\n"
        b"RCPT TO:<bob@remote.example> NOTIFY=NEVER\r\nDATA\r\nhi\r\n.\r\nQUIT\r\n",
        server=server,
    )
    conn.account = MailAccount()
    await conn.run()
    assert replies(out)[-3:] == [
        "354 end data with <CRLF>.<CRLF>",
        "250 2.0.0 queued",
        "221 2.0.0 goodbye",
    ]
    request, raw = seen[0]
    assert request == submission.Request(
        sender="ann@x.example",
        recipients=(queue.Recipient("bob@remote.example", "NEVER", None),),
        ret="HDRS",
        envid="E1",
        client_name="c.example",
    )
    assert raw == b"hi\r\n"
    assert (made[-1].commits, made[-1].rollbacks) == (1, 0)


async def test_a_message_the_submission_policy_refuses_is_rolled_back(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    seen: list[tuple[submission.Request, bytes]] = []
    record_submission(monkeypatch, seen, submission.Reply(554, "5.6.0 refused"))
    made: list[RecordingSession] = []
    server = make_server(smtpd.MODE_SUBMISSION, implicit=True, sessions=recording_sessions(made))
    conn, out = make_connection(
        b"EHLO c.example\r\nMAIL FROM:<ann@x.example>\r\n"
        b"RCPT TO:<bob@remote.example>\r\nDATA\r\nhi\r\n.\r\n",
        server=server,
    )
    conn.account = MailAccount()
    await conn.run()
    assert replies(out)[-1] == "554 5.6.0 refused"
    assert (made[-1].commits, made[-1].rollbacks) == (0, 1)
