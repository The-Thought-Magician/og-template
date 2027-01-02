"""IMAP and ManageSieve against the test database: one connection runs a short conversation.

Each test makes its own domain, so the tests do not depend on each other. The connection reads
from a fed stream and writes to a fake socket, so no network port is opened.
"""

import asyncio
import base64
import secrets

from fastapi import FastAPI

from app.mailserver import accounts
from app.mailserver.imap_session import Connection, Shared
from app.mailserver.managesieve import ManageConnection
from app.mailserver.settings_imap import ImapSettings
from app.mailserver.settings_mail import MailserverSettings
from tests.mailserver.fakes import FakeWriter, as_writer

PASSWORD = "correct horse battery"
MESSAGE = b"Subject: hi\r\n\r\nbody\r\n"


async def _account(app: FastAPI) -> str:
    domain = f"{secrets.token_hex(4)}.example"
    settings = MailserverSettings(_env_file=None, hostname="mail.example.com")  # pyright: ignore[reportCallIssue]
    async with app.state.sessions() as session:
        await accounts.add_domain(session, domain)
        await accounts.create_account(session, f"ann@{domain}", PASSWORD, settings)
        await session.commit()
    return f"ann@{domain}"


def _shared(app: FastAPI, plain: bool = True) -> Shared:
    return Shared(
        sessions=app.state.sessions,
        mail=MailserverSettings(_env_file=None),  # pyright: ignore[reportCallIssue]
        imap=ImapSettings(_env_file=None, imap_plain_login=plain),  # pyright: ignore[reportCallIssue]
        tls_context=None,
    )


def _stream(wire: bytes) -> asyncio.StreamReader:
    reader = asyncio.StreamReader()
    reader.feed_data(wire)
    reader.feed_eof()
    return reader


async def test_imap_conversation_appends_fetches_and_expunges(app: FastAPI) -> None:
    user = await _account(app)
    wire = (
        f'a1 LOGIN {user} "{PASSWORD}"\r\n'.encode()
        + b"a2 SELECT INBOX\r\n"
        + b"a3 APPEND INBOX {%d}\r\n" % len(MESSAGE)
        + MESSAGE
        + b"\r\n"
        + b"a4 FETCH 1 (FLAGS UID BODY.PEEK[HEADER.FIELDS (SUBJECT)])\r\n"
        + b"a5 STORE 1 +FLAGS (\\Deleted)\r\n"
        + b"a6 EXPUNGE\r\n"
        + b"a7 STATUS INBOX (MESSAGES)\r\n"
        + b"a8 LOGOUT\r\n"
    )
    writer = FakeWriter()
    await Connection(_shared(app), _stream(wire), as_writer(writer)).run()
    out = writer.out
    assert b"a1 OK" in out
    assert b"a2 OK [READ-WRITE] SELECT completed" in out
    assert b"APPENDUID" in out
    assert b"Subject: hi" in out
    assert b"* 1 EXPUNGE" in out
    assert b"a6 OK" in out
    assert b"MESSAGES 0" in out
    assert b"a8 OK" in out


async def test_imap_refuses_a_wrong_password_and_plain_login_when_off(app: FastAPI) -> None:
    user = await _account(app)
    writer = FakeWriter()
    await Connection(
        _shared(app), _stream(f"a1 LOGIN {user} nope\r\n".encode()), as_writer(writer)
    ).run()
    assert b"a1 NO" in writer.out
    assert b"AUTHENTICATIONFAILED" in writer.out

    writer = FakeWriter()
    wire = f"a1 LOGIN {user} {PASSWORD}\r\n".encode()
    await Connection(_shared(app, plain=False), _stream(wire), as_writer(writer)).run()
    assert b"PRIVACYREQUIRED" in writer.out


async def test_imap_refuses_folder_commands_before_log_in(app: FastAPI) -> None:
    writer = FakeWriter()
    await Connection(_shared(app), _stream(b"a1 SELECT INBOX\r\n"), as_writer(writer)).run()
    assert b"a1 BAD" in writer.out


async def test_managesieve_puts_activates_and_lists(app: FastAPI) -> None:
    user = await _account(app)
    script = b'require ["fileinto"];\nfileinto "Two";\n'
    token = base64.b64encode(b"\x00" + user.encode() + b"\x00" + PASSWORD.encode()).decode()
    wire = (
        f'AUTHENTICATE "PLAIN" "{token}"\r\n'.encode()
        + b'PUTSCRIPT "main" {%d+}\r\n' % len(script)
        + script
        + b"\r\n"
        + b'SETACTIVE "main"\r\n'
        + b"LISTSCRIPTS\r\n"
        + b"LOGOUT\r\n"
    )
    writer = FakeWriter()
    await ManageConnection(_shared(app), _stream(wire), as_writer(writer)).run()
    out = writer.out
    assert b'"main" ACTIVE' in out
    assert out.count(b"OK") >= 4
