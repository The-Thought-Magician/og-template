"""ManageSieve (app/mailserver/managesieve.py): the replies a client sees for each command, the
sign-in limits, the TLS rules, the script actions on the test database, and the listener's slot
handling.

Each test that touches the database opens its own domain. Connections read from a fed stream and
write to a fake socket, so no port is opened.
"""

import asyncio
import base64
import secrets
import uuid
from collections.abc import Callable, Coroutine
from ssl import SSLContext
from typing import cast

import pytest
from fastapi import FastAPI
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.mailserver import accounts, managesieve
from app.mailserver.imap_session import Shared
from app.mailserver.imap_wire import ProtocolError
from app.mailserver.managesieve import ManageConnection
from app.mailserver.settings_imap import ImapSettings
from app.mailserver.settings_mail import MailserverSettings
from tests.mailserver.fakes import FakeWriter, as_writer, make_tls_context, refusing_sessions

PASSWORD = "correct horse battery"
SCRIPT = b'require ["fileinto"];\nfileinto "Two";\n'
BROKEN = b"frobnicate;\n"

# What managesieve.listen hands to asyncio.start_server as the client callback.
Handle = Callable[[asyncio.StreamReader, asyncio.StreamWriter], Coroutine[object, object, None]]


def _settings() -> MailserverSettings:
    return MailserverSettings.model_validate({"hostname": "mail.example.com", "greylisting": False})


def _shared(
    sessions: async_sessionmaker[AsyncSession] | None = None,
    *,
    tls: SSLContext | None = None,
    **imap_values: object,
) -> Shared:
    """A Shared for one test. Without sessions, any database use fails the test."""
    imap = ImapSettings.model_validate({"imap_plain_login": True, **imap_values})
    return Shared(
        sessions=sessions or refusing_sessions(),
        mail=_settings(),
        imap=imap,
        tls_context=tls,
    )


def _broken_sessions() -> async_sessionmaker[AsyncSession]:
    """Opening a session fails with a message that must never reach the client or the log."""

    def open_session() -> AsyncSession:
        raise RuntimeError("the database said a secret")

    return cast(async_sessionmaker[AsyncSession], open_session)


def _stream(data: bytes) -> asyncio.StreamReader:
    reader = asyncio.StreamReader()
    reader.feed_data(data)
    reader.feed_eof()
    return reader


async def _talk(
    wire: bytes, shared: Shared | None = None, account_id: uuid.UUID | None = None
) -> bytes:
    """Run one connection over the wire bytes and return everything it wrote."""
    writer = FakeWriter()
    conn = ManageConnection(shared or _shared(), _stream(wire), as_writer(writer))
    conn.account_id = account_id
    await conn.run()
    return writer.out


def _auth(user: str, secret: str = PASSWORD) -> bytes:
    token = base64.b64encode(b"\x00" + user.encode() + b"\x00" + secret.encode()).decode()
    return f'AUTHENTICATE "PLAIN" "{token}"\r\n'.encode()


async def _account(app: FastAPI) -> str:
    domain = f"{secrets.token_hex(4)}.example"
    async with app.state.sessions() as session:
        await accounts.add_domain(session, domain)
        await accounts.create_account(session, f"ann@{domain}", PASSWORD, _settings())
        await session.commit()
    return f"ann@{domain}"


async def test_capability_offers_plain_sign_in_only_when_it_is_allowed() -> None:
    out = await _talk(b"CAPABILITY\r\n")
    assert b'"SASL" "PLAIN"' in out
    assert b"STARTTLS" not in out


async def test_capability_offers_starttls_and_hides_plain_until_tls_is_on() -> None:
    shared = _shared(tls=make_tls_context(), imap_plain_login=False)
    out = await _talk(b"", shared)
    assert b'"STARTTLS"' in out
    assert b"SASL" not in out

    writer = FakeWriter()
    conn = ManageConnection(shared, _stream(b""), as_writer(writer))
    conn.tls = True
    await conn.run()
    assert b'"SASL" "PLAIN"' in writer.out
    assert b"STARTTLS" not in writer.out


async def test_logout_says_goodbye_and_ends_the_conversation() -> None:
    out = await _talk(b"NOOP\r\nLOGOUT\r\nNOOP\r\n")
    assert out.endswith(b'OK "Logout"\r\n')
    assert out.count(b'OK "Logout"') == 1


async def test_a_line_without_a_command_word_is_refused() -> None:
    out = await _talk(b'\r\n"NOOP"\r\n')
    assert out.count(b'NO "the command is not valid"\r\n') == 2


async def test_commands_before_log_in_are_refused_with_a_sentence() -> None:
    out = await _talk(b"LISTSCRIPTS\r\n")
    assert b'NO "log in first"\r\n' in out


async def test_an_unknown_command_after_log_in_is_refused() -> None:
    out = await _talk(b"FROBNICATE\r\n", account_id=uuid.uuid4())
    assert b'NO "the command is not known"\r\n' in out


async def test_starttls_is_refused_when_this_server_has_no_tls() -> None:
    out = await _talk(b"STARTTLS\r\n")
    assert b'NO "TLS is not set up on this server"\r\n' in out


async def test_starttls_is_refused_when_tls_is_already_on() -> None:
    writer = FakeWriter()
    conn = ManageConnection(
        _shared(tls=make_tls_context()), _stream(b"STARTTLS\r\n"), as_writer(writer)
    )
    conn.tls = True
    await conn.run()
    assert b'NO "TLS is already on"\r\n' in writer.out
    assert writer.tls_started is False


async def test_starttls_turns_tls_on_and_sends_the_go_ahead_first() -> None:
    writer = FakeWriter()
    conn = ManageConnection(
        _shared(tls=make_tls_context()), _stream(b"STARTTLS\r\n"), as_writer(writer)
    )
    await conn.run()
    assert b'OK "Begin TLS negotiation now"\r\n' in writer.out
    assert writer.tls_started is True
    assert conn.tls is True


async def test_authenticate_refuses_a_method_other_than_plain() -> None:
    out = await _talk(b'AUTHENTICATE "LOGIN" "x"\r\n')
    assert b'NO "that authentication method is not supported"' in out


async def test_authenticate_without_an_initial_response_is_refused() -> None:
    out = await _talk(b'AUTHENTICATE "PLAIN"\r\n')
    assert b'NO "send the PLAIN initial response with AUTHENTICATE"' in out


async def test_plain_sign_in_is_refused_until_tls_is_on_when_plain_is_off() -> None:
    out = await _talk(_auth("ann@example.com"), _shared(imap_plain_login=False))
    assert b'NO (ENCRYPT-NEEDED) "log in only after TLS is on"' in out


@pytest.mark.parametrize(
    "token",
    [
        "!!!",  # not base64
        base64.b64encode(b"ann\x00secret").decode(),  # two parts, not three
    ],
)
async def test_malformed_sign_in_data_is_refused(token: str) -> None:
    out = await _talk(f'AUTHENTICATE "PLAIN" "{token}"\r\n'.encode())
    assert b'NO "the sign-in data is not valid"' in out


async def test_a_second_sign_in_on_the_same_connection_is_refused() -> None:
    out = await _talk(_auth("ann@example.com"), account_id=uuid.uuid4())
    assert b"already logged in" in out


async def test_a_right_password_signs_in_and_the_next_command_runs(app: FastAPI) -> None:
    user = await _account(app)
    out = await _talk(_auth(user) + b"LISTSCRIPTS\r\n", _shared(app.state.sessions))
    assert b"authentication failed" not in out
    assert out.endswith(b"OK\r\nOK\r\n")


async def test_three_failed_sign_ins_end_the_connection(app: FastAPI) -> None:
    user = await _account(app)
    wire = _auth(user, "wrong") * 3 + b"LISTSCRIPTS\r\n"
    out = await _talk(wire, _shared(app.state.sessions))
    assert out.count(b'NO "authentication failed"') == 3
    assert out.endswith(b'BYE "too many failed sign-ins"\r\n')


async def test_a_script_is_kept_read_back_renamed_and_deleted(app: FastAPI) -> None:
    user = await _account(app)
    wire = (
        _auth(user)
        + b'PUTSCRIPT "main" {%d+}\r\n' % len(SCRIPT)
        + SCRIPT
        + b"\r\n"
        + b'GETSCRIPT "main"\r\n'
        + b'RENAMESCRIPT "main" "moved"\r\n'
        + b'DELETESCRIPT "moved"\r\n'
        + b'GETSCRIPT "moved"\r\n'
    )
    out = await _talk(wire, _shared(app.state.sessions))
    assert b"{%d}\r\n%s\r\nOK\r\n" % (len(SCRIPT), SCRIPT) in out
    assert b'NO (NONEXISTENT) "there is no script with that name"' in out


async def test_a_synchronizing_literal_from_the_client_is_read_and_kept(app: FastAPI) -> None:
    user = await _account(app)
    wire = (
        _auth(user)
        + b'PUTSCRIPT "main" {%d}\r\n' % len(SCRIPT)
        + SCRIPT
        + b"\r\n"
        + b'GETSCRIPT "main"\r\n'
    )
    out = await _talk(wire, _shared(app.state.sessions))
    assert b"{%d}\r\n%s\r\nOK\r\n" % (len(SCRIPT), SCRIPT) in out


async def test_a_script_over_the_size_limit_is_refused_with_quota_and_the_connection_goes_on(
    app: FastAPI,
) -> None:
    """The literal is read whole, so the connection stays in step: the next command is answered."""
    user = await _account(app)
    big = b"# " + b"x" * 200 + b"\n"
    wire = (
        _auth(user) + b'PUTSCRIPT "main" {%d}\r\n' % len(big) + big + b"\r\n" + b"LISTSCRIPTS\r\n"
    )
    out = await _talk(wire, _shared(app.state.sessions, sieve_max_script_bytes=100))
    refused = b'NO (QUOTA/MAXSIZE) "the script is larger than this server keeps"\r\n'
    assert out.endswith(b"OK\r\n" + refused + b"OK\r\n")


async def test_a_literal_over_the_script_literal_cap_ends_the_connection(app: FastAPI) -> None:
    """The literal cap is its own and fixed: a larger literal is refused, and the reading stops."""
    user = await _account(app)
    size = managesieve.SCRIPT_LITERAL_BYTES + 1
    wire = _auth(user) + b'PUTSCRIPT "main" {%d+}\r\n' % size
    out = await _talk(wire, _shared(app.state.sessions))
    assert out.endswith(b'NO "the literal is too large"\r\n')


async def test_the_active_script_cannot_be_deleted_and_can_be_deactivated(app: FastAPI) -> None:
    user = await _account(app)
    wire = (
        _auth(user)
        + b'PUTSCRIPT "main" {%d+}\r\n' % len(SCRIPT)
        + SCRIPT
        + b"\r\n"
        + b'SETACTIVE "main"\r\n'
        + b'DELETESCRIPT "main"\r\n'
        + b"LISTSCRIPTS\r\n"
        + b'SETACTIVE ""\r\n'
        + b"LISTSCRIPTS\r\n"
    )
    out = await _talk(wire, _shared(app.state.sessions))
    assert b'NO (ACTIVE) "the active script cannot be deleted"' in out
    assert b'"main" ACTIVE\r\nOK\r\n' in out
    assert out.endswith(b'"main"\r\nOK\r\n')


async def test_check_script_says_ok_for_a_good_script_and_refuses_a_bad_one() -> None:
    logged_in = uuid.uuid4()
    good = await _talk(
        b"CHECKSCRIPT {%d+}\r\n" % len(SCRIPT) + SCRIPT + b"\r\n", account_id=logged_in
    )
    assert good.split(b"\r\n")[-2] == b"OK"
    bad = await _talk(
        b"CHECKSCRIPT {%d+}\r\n" % len(BROKEN) + BROKEN + b"\r\n", account_id=logged_in
    )
    assert bad.split(b"\r\n")[-2].startswith(b"NO ")


async def test_have_space_says_ok_up_to_the_limit_and_refuses_above_it() -> None:
    shared = _shared(sieve_max_script_bytes=100)
    out = await _talk(
        b'HAVESPACE "main" 100\r\nHAVESPACE "main" 101\r\n',
        shared,
        account_id=uuid.uuid4(),
    )
    assert out.split(b"\r\n")[-3] == b"OK"
    assert (
        out.split(b"\r\n")[-2]
        == b'NO (QUOTA/MAXSIZE) "the script is larger than this server keeps"'
    )


@pytest.mark.parametrize("size", ["x1", "-5", "\u00b2"])
async def test_have_space_refuses_a_size_that_is_not_plain_digits(size: str) -> None:
    out = await _talk(f'HAVESPACE "main" "{size}"\r\n'.encode(), account_id=uuid.uuid4())
    assert b'NO "HAVESPACE needs a size in bytes"' in out
    assert b"could not do that now" not in out


async def test_have_space_refuses_a_bad_name_and_a_wrong_argument_count() -> None:
    out = await _talk(b'HAVESPACE "bad name!" 5\r\nHAVESPACE "main"\r\n', account_id=uuid.uuid4())
    assert b'NO "the script name may use' in out
    assert b'NO "HAVESPACE needs a name and a size"' in out


@pytest.mark.parametrize(
    "line,sentence",
    [
        (b"GETSCRIPT\r\n", b'NO "the command needs one argument"'),
        (b'PUTSCRIPT "main"\r\n', b'NO "PUTSCRIPT needs a name and a script"'),
        (b'RENAMESCRIPT "main"\r\n', b'NO "RENAMESCRIPT needs two names"'),
        (b"SETACTIVE\r\n", b'NO "the command needs one argument"'),
        (b"DELETESCRIPT\r\n", b'NO "the command needs one argument"'),
    ],
)
async def test_a_script_command_with_the_wrong_arguments_is_refused(
    line: bytes, sentence: bytes
) -> None:
    out = await _talk(line, account_id=uuid.uuid4())
    assert sentence in out


async def test_a_database_failure_gets_a_plain_refusal_and_no_text_is_logged(
    caplog: pytest.LogCaptureFixture,
) -> None:
    out = await _talk(b"LISTSCRIPTS\r\n", _shared(_broken_sessions()), uuid.uuid4())
    assert b'NO "the server could not do that now"' in out
    assert b"secret" not in out
    assert "RuntimeError" in caplog.text
    assert "secret" not in caplog.text


async def test_list_is_refused_before_log_in_when_called_directly() -> None:
    writer = FakeWriter()
    conn = ManageConnection(_shared(), _stream(b""), as_writer(writer))
    with pytest.raises(ProtocolError, match="log in first"):
        await conn._list()


async def test_a_silent_client_is_disconnected_after_the_pre_sign_in_timeout(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(managesieve, "PRE_AUTH_TIMEOUT_SECONDS", 0.01)
    writer = FakeWriter()
    await ManageConnection(_shared(), asyncio.StreamReader(), as_writer(writer)).run()
    assert writer.out.endswith(b'BYE "Timed out, so the connection closes"\r\n')


async def test_a_client_that_hangs_up_mid_line_gets_no_reply_to_that_line() -> None:
    out = await _talk(b"NOOP")
    assert out.count(b"OK\r\n") == 1  # only the greeting's own OK; NOOP was never answered


async def test_a_literal_over_the_pre_sign_in_limit_is_refused_and_the_connection_ends() -> None:
    limit = managesieve.PRE_AUTH_LITERAL_BYTES + 1
    out = await _talk(b'PUTSCRIPT "main" {%d+}\r\n' % limit)
    assert out.endswith(b'NO "the literal is too large"\r\n')


def test_a_reply_text_with_a_line_break_goes_as_a_literal_so_it_cannot_end_the_line() -> None:
    assert managesieve.quoted("a\nb") == b"{3}\r\na\nb"
    assert managesieve.quoted('say "hi" \\') == b'"say \\"hi\\" \\\\"'


async def test_a_failed_connection_is_closed_and_gives_its_slot_back(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    captured: dict[str, Handle] = {}
    failures = [True, False]
    served: list[bool] = []

    class Scripted:
        def __init__(
            self, shared: Shared, reader: asyncio.StreamReader, writer: asyncio.StreamWriter
        ) -> None:
            self.fails = failures.pop(0)

        async def run(self) -> None:
            if self.fails:
                raise RuntimeError("the client broke")
            served.append(True)

    async def fake_start(handle: Handle, **options: object) -> object:
        captured["handle"] = handle
        return object()

    monkeypatch.setattr(managesieve.asyncio, "start_server", fake_start)
    monkeypatch.setattr(managesieve, "ManageConnection", Scripted)
    shared = _shared(imap_max_connections=10, imap_max_connections_per_ip=1)
    await managesieve.listen(shared, 1, host="127.0.0.1")
    handle = captured["handle"]
    await handle(asyncio.StreamReader(), as_writer(FakeWriter(peer="192.0.2.9")))
    await handle(asyncio.StreamReader(), as_writer(FakeWriter(peer="192.0.2.9")))
    assert served == [True]
    assert "RuntimeError" in caplog.text
    assert "the client broke" not in caplog.text
