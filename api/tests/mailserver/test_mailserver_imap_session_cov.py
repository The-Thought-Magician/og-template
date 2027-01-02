"""Each reply and limit of one IMAP connection, driven through run() with a fed stream.

A connection that has not signed in, or that is given an account id up front, answers without
a query. The sign-in, folder and removal tests use the test database.
"""

import asyncio
import base64
import secrets
import uuid
from ssl import SSLContext

import pytest
from fastapi import FastAPI
from sqlalchemy.ext.asyncio import AsyncSession

from app.mailserver import accounts, imap_session
from app.mailserver.imap_session import Connection, Shared
from app.mailserver.imap_wire import ProtocolError
from app.mailserver.settings_imap import ImapSettings
from app.mailserver.settings_mail import MailserverSettings
from app.mailserver.tables_mail import MailAccount
from tests.mailserver.fakes import FakeWriter, as_writer, make_tls_context, refusing_sessions

PASSWORD = "correct horse battery"
MESSAGE = b"Subject: hi\r\n\r\nbody\r\n"


def _shared(
    app: FastAPI | None = None, *, tls: SSLContext | None = None, plain: bool = True
) -> Shared:
    return Shared(
        sessions=app.state.sessions if app is not None else refusing_sessions(),
        mail=MailserverSettings(_env_file=None),  # pyright: ignore[reportCallIssue]
        imap=ImapSettings(_env_file=None, imap_plain_login=plain),  # pyright: ignore[reportCallIssue]
        tls_context=tls,
    )


async def _talk(
    wire: bytes,
    shared: Shared,
    *,
    account_id: uuid.UUID | None = None,
    tls: bool = False,
    hang: bool = False,
) -> tuple[Connection, FakeWriter]:
    """Run one connection over `wire`. With `hang` the stream stays open after the wire."""
    reader = asyncio.StreamReader()
    reader.feed_data(wire)
    if not hang:
        reader.feed_eof()
    writer = FakeWriter()
    conn = Connection(shared, reader, as_writer(writer), tls=tls, account_id=account_id)
    await conn.run()
    return conn, writer


async def _account(app: FastAPI) -> str:
    domain = f"{secrets.token_hex(4)}.example"
    settings = MailserverSettings(_env_file=None, hostname="mail.example.com")  # pyright: ignore[reportCallIssue]
    async with app.state.sessions() as session:
        await accounts.add_domain(session, domain)
        await accounts.create_account(session, f"ann@{domain}", PASSWORD, settings)
        await session.commit()
    return f"ann@{domain}"


async def test_greeting_offers_starttls_only_while_the_stream_is_plain() -> None:
    _, with_tls = await _talk(b"", _shared(tls=make_tls_context()))
    _, without_tls = await _talk(b"", _shared(plain=False))
    _, after_tls = await _talk(b"", _shared(tls=make_tls_context()), tls=True)
    assert b" STARTTLS" in with_tls.out
    assert b"STARTTLS" not in without_tls.out
    assert b"STARTTLS" not in after_tls.out
    assert b"AUTH=PLAIN" in after_tls.out
    assert b"LOGINDISABLED" in without_tls.out


async def test_capability_command_lists_the_words_and_answers_ok() -> None:
    _, writer = await _talk(b"a1 CAPABILITY\r\n", _shared())
    assert b"* CAPABILITY IMAP4rev2" in writer.out
    assert b"a1 OK CAPABILITY completed\r\n" in writer.out


async def test_noop_and_check_answer_ok_before_log_in() -> None:
    _, writer = await _talk(b"a1 NOOP\r\na2 CHECK\r\n", _shared())
    assert b"a1 OK NOOP completed\r\n" in writer.out
    assert b"a2 OK CHECK completed\r\n" in writer.out


async def test_uid_without_a_command_or_with_a_list_gets_bad() -> None:
    _, writer = await _talk(b"a1 UID\r\na2 UID (FLAGS)\r\n", _shared())
    assert b"a1 BAD UID needs a command\r\n" in writer.out
    assert b"a2 BAD UID needs a command\r\n" in writer.out


async def test_uid_refuses_a_command_that_has_no_uid_form() -> None:
    _, writer = await _talk(b"a1 UID CAPABILITY\r\n", _shared())
    assert writer.out.endswith(b"a1 BAD UID cannot be used with CAPABILITY\r\n")


async def test_unknown_command_after_log_in_gets_bad() -> None:
    _, writer = await _talk(b"a1 FROBNICATE\r\n", _shared(), account_id=uuid.uuid4())
    assert writer.out.endswith(b"a1 BAD the command FROBNICATE is not known\r\n")


async def test_folder_commands_before_select_get_bad() -> None:
    _, writer = await _talk(
        b"a1 FETCH 1 (FLAGS)\r\na2 CLOSE\r\n", _shared(), account_id=uuid.uuid4()
    )
    assert b"a1 BAD select a folder first\r\n" in writer.out
    assert b"a2 BAD select a folder first\r\n" in writer.out


async def test_id_and_namespace_answer_after_log_in() -> None:
    _, writer = await _talk(b"a1 ID NIL\r\na2 NAMESPACE\r\n", _shared(), account_id=uuid.uuid4())
    assert b"* ID NIL\r\na1 OK ID completed\r\n" in writer.out
    assert b'* NAMESPACE (("" "/")) NIL NIL\r\na2 OK NAMESPACE completed\r\n' in writer.out


async def test_starttls_without_tls_set_up_gets_no() -> None:
    _, writer = await _talk(b"a1 STARTTLS\r\n", _shared())
    assert writer.out.endswith(b"a1 NO TLS is not set up on this server\r\n")


async def test_starttls_on_a_tls_connection_gets_bad() -> None:
    _, writer = await _talk(b"a1 STARTTLS\r\n", _shared(tls=make_tls_context()), tls=True)
    assert writer.out.endswith(b"a1 BAD TLS is already on\r\n")


async def test_starttls_after_log_in_gets_bad() -> None:
    _, writer = await _talk(
        b"a1 STARTTLS\r\n", _shared(tls=make_tls_context()), account_id=uuid.uuid4()
    )
    assert writer.out.endswith(b"a1 BAD TLS must start before the log in\r\n")


async def test_starttls_starts_tls_when_nothing_follows() -> None:
    conn, writer = await _talk(b"a1 STARTTLS\r\n", _shared(tls=make_tls_context()))
    assert writer.out.endswith(b"a1 OK Begin TLS negotiation now\r\n")
    assert writer.tls_started is True
    assert conn.tls is True


async def test_login_twice_gets_bad() -> None:
    _, writer = await _talk(b"a1 LOGIN ann pw\r\n", _shared(), account_id=uuid.uuid4())
    assert writer.out.endswith(b"a1 BAD already logged in\r\n")


async def test_login_needs_a_name_and_a_password() -> None:
    _, writer = await _talk(b"a1 LOGIN ann\r\n", _shared())
    assert writer.out.endswith(b"a1 BAD LOGIN needs a name and a password\r\n")


@pytest.mark.parametrize("line", ["a1 AUTHENTICATE\r\n", "a1 AUTHENTICATE LOGIN\r\n"])
async def test_authenticate_refuses_a_method_other_than_plain(line: str) -> None:
    _, writer = await _talk(line.encode(), _shared())
    assert writer.out.endswith(b"a1 NO that authentication method is not supported\r\n")


async def test_authenticate_plain_is_refused_without_tls_when_plain_login_is_off() -> None:
    _, writer = await _talk(b'a1 AUTHENTICATE PLAIN "AAAA"\r\n', _shared(plain=False))
    assert writer.out.endswith(b"a1 NO [PRIVACYREQUIRED] log in only after TLS is on\r\n")


async def test_authenticate_after_log_in_gets_bad() -> None:
    _, writer = await _talk(b'a1 AUTHENTICATE PLAIN "AAAA"\r\n', _shared(), account_id=uuid.uuid4())
    assert writer.out.endswith(b"a1 BAD already logged in\r\n")


async def test_authenticate_cancelled_with_a_star_is_bad() -> None:
    _, writer = await _talk(b"a1 AUTHENTICATE PLAIN\r\n*\r\n", _shared())
    assert b"+ \r\n" in writer.out
    assert writer.out.endswith(b"a1 BAD authentication was cancelled\r\n")


async def test_client_that_hangs_up_mid_sign_in_gets_no_reply() -> None:
    _, writer = await _talk(b"a1 AUTHENTICATE PLAIN\r\n", _shared())
    assert b"+ \r\n" in writer.out
    assert b"a1 " not in writer.out


@pytest.mark.parametrize(
    "initial",
    [
        "!!!",  # not base64
        "=",  # an empty sign-in
        base64.b64encode(b"ann\x00pw").decode(),  # two parts, not three
        base64.b64encode(b"\x00ann\x00\xff").decode(),  # a password that is not UTF-8
    ],
)
async def test_plain_sign_in_data_that_is_not_valid_is_refused(initial: str) -> None:
    _, writer = await _talk(f'a1 AUTHENTICATE PLAIN "{initial}"\r\n'.encode(), _shared())
    assert writer.out.endswith(b"a1 NO the sign-in data is not valid\r\n")


@pytest.mark.parametrize("shape", ["initial", "continuation"])
async def test_plain_sign_in_with_the_right_password_logs_in(app: FastAPI, shape: str) -> None:
    user = await _account(app)
    token = base64.b64encode(b"\x00" + user.encode() + b"\x00" + PASSWORD.encode()).decode()
    if shape == "initial":
        wire = f'a1 AUTHENTICATE PLAIN "{token}"\r\n'.encode()
    else:
        wire = f"a1 AUTHENTICATE PLAIN\r\n{token}\r\n".encode()
    conn, writer = await _talk(wire, _shared(app))
    assert conn.account_id is not None
    assert writer.out.endswith(b"a1 OK AUTHENTICATE completed\r\n")


async def test_three_failed_sign_ins_close_the_connection(app: FastAPI) -> None:
    user = await _account(app)
    wire = b"".join(f'a{n} LOGIN {user} "wrong"\r\n'.encode() for n in (1, 2, 3))
    conn, writer = await _talk(wire, _shared(app))
    assert writer.out.count(b"a1 NO [AUTHENTICATIONFAILED]") == 1
    assert writer.out.count(b"[AUTHENTICATIONFAILED]") == 3
    assert writer.out.count(b"BYE") == 1
    assert writer.out.endswith(b"* BYE too many failed sign-ins\r\n")
    assert conn.closing is True
    assert conn.account_id is None


async def test_a_good_sign_in_clears_the_failed_count(app: FastAPI) -> None:
    user = await _account(app)
    wire = (
        f'a1 LOGIN {user} "wrong"\r\na2 LOGIN {user} "wrong"\r\na3 LOGIN {user} "{PASSWORD}"\r\n'
    ).encode()
    conn, writer = await _talk(wire, _shared(app))
    assert conn.account_id is not None
    assert conn.failed_sign_ins == 0
    assert b"BYE" not in writer.out
    assert b"a3 OK LOGIN completed\r\n" in writer.out


async def test_enable_with_no_known_extension_sends_no_enabled_line() -> None:
    _, writer = await _talk(b"a1 ENABLE IMAP4rev2\r\n", _shared(), account_id=uuid.uuid4())
    assert b"* ENABLED" not in writer.out
    assert writer.out.endswith(b"a1 OK ENABLE completed\r\n")


async def test_enable_qresync_turns_on_condstore_and_is_reported_once() -> None:
    wire = b"a1 ENABLE QRESYNC\r\na2 ENABLE QRESYNC\r\na3 ENABLE CONDSTORE\r\n"
    conn, writer = await _talk(wire, _shared(), account_id=uuid.uuid4())
    assert conn.enabled == {"CONDSTORE", "QRESYNC"}
    assert writer.out.count(b"* ENABLED") == 1
    assert b"* ENABLED CONDSTORE QRESYNC\r\n" in writer.out
    assert b"a3 OK ENABLE completed\r\n" in writer.out


async def test_unselect_keeps_messages_that_are_flagged_deleted(app: FastAPI) -> None:
    user = await _account(app)
    wire = (
        f'a1 LOGIN {user} "{PASSWORD}"\r\n'.encode()
        + b"a2 APPEND INBOX {%d}\r\n" % len(MESSAGE)
        + MESSAGE
        + b"\r\n"
        + b"a3 SELECT INBOX\r\n"
        + b"a4 STORE 1 +FLAGS (\\Deleted)\r\n"
        + b"a5 UNSELECT\r\n"
        + b"a6 SELECT INBOX\r\n"
    )
    _, writer = await _talk(wire, _shared(app))
    assert b"a5 OK UNSELECT completed\r\n" in writer.out
    after_unselect = writer.out.split(b"a5 OK UNSELECT completed\r\n")[1]
    assert b"* 1 EXISTS\r\n" in after_unselect


async def test_uid_expunge_without_a_set_gets_bad(app: FastAPI) -> None:
    user = await _account(app)
    wire = f'a1 LOGIN {user} "{PASSWORD}"\r\na2 SELECT INBOX\r\na3 UID EXPUNGE\r\n'.encode()
    _, writer = await _talk(wire, _shared(app))
    assert writer.out.endswith(b"a3 BAD UID EXPUNGE needs a set\r\n")


async def test_signed_in_account_that_no_longer_exists_gets_no(app: FastAPI) -> None:
    _, writer = await _talk(
        b"a1 STATUS INBOX (MESSAGES)\r\n", _shared(app), account_id=uuid.uuid4()
    )
    assert writer.out.endswith(b"a1 NO the mailbox does not exist\r\n")


async def test_a_command_that_cannot_be_read_gets_bad_and_the_connection_ends() -> None:
    wire = b"a1 SEARCH " + b"(" * 40 + b")" * 40 + b"\r\na2 NOOP\r\n"
    _, writer = await _talk(wire, _shared())
    assert b"* BAD " in writer.out
    assert b"a2 OK" not in writer.out


async def test_silent_client_is_disconnected_after_the_pre_sign_in_timeout(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(imap_session, "PRE_AUTH_TIMEOUT_SECONDS", 0.01)
    _, writer = await _talk(b"", _shared(), hang=True)
    assert writer.out.endswith(b"* BYE Timed out, so the connection closes\r\n")


async def test_folder_work_refuses_a_connection_that_has_not_signed_in() -> None:
    conn = Connection(_shared(), asyncio.StreamReader(), as_writer(FakeWriter()))

    async def work(db: AsyncSession, account: MailAccount) -> None:
        raise AssertionError("no work may run before log in")

    with pytest.raises(ProtocolError, match="log in first"):
        await conn._account_tx(work)


async def test_idle_refuses_a_connection_that_has_not_signed_in() -> None:
    conn = Connection(_shared(), asyncio.StreamReader(), as_writer(FakeWriter()))
    with pytest.raises(ProtocolError, match="log in first"):
        await conn._idle("a1")
