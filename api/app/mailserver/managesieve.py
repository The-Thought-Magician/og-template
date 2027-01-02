"""ManageSieve (RFC 5804) on its own port: a mail client uploads, lists, checks and activates
scripts.

Replies have no tags. Each command is OK, NO or BYE, with an optional response code in brackets
and a quoted sentence. The server uses SASL PLAIN with the initial response only (the client sends
it with AUTHENTICATE, which is what common clients do); a client that waits for a challenge is
refused with a plain sentence. Scripts are kept in the database, checked by the same parser that
runs them, and size-limited by MAILSERVER_SIEVE_MAX_SCRIPT_BYTES.
"""

import asyncio
import base64
import contextlib
import logging
import ssl
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from app.mailserver import accounts, guard
from app.mailserver.imap_session import Shared
from app.mailserver.imap_wire import Atom, ClientGone, ProtocolError, read_text, text, tokens_of
from app.mailserver.sieve_parse import SUPPORTED_EXTENSIONS
from app.mailserver.sieve_store import (
    ScriptError,
    check_name,
    check_text,
    delete_script,
    get_script,
    list_scripts,
    put_script,
    rename_script,
    set_active,
)

logger = logging.getLogger(__name__)
READER_LIMIT = 65_536
COMMAND_TIMEOUT_SECONDS = 30 * 60
# Before sign-in: two minutes per command and 4 KB per literal, the same as IMAP.
PRE_AUTH_TIMEOUT_SECONDS = 2 * 60
PRE_AUTH_LITERAL_BYTES = 4096
# After sign-in a literal is read whole and held in memory, so it has a fixed cap of its own. A
# script over MAILSERVER_SIEVE_MAX_SCRIPT_BYTES is read and then refused with QUOTA/MAXSIZE, and the
# connection goes on.
SCRIPT_LITERAL_BYTES = 1_048_576
MAX_FAILED_SIGN_INS = 3
OPEN_COMMANDS = ("CAPABILITY", "NOOP", "LOGOUT", "STARTTLS", "AUTHENTICATE")


def quoted(value: str) -> bytes:
    """A quoted string for a reply, or a literal when the text has a line break."""
    data = value.encode("utf-8")
    if b"\r" in data or b"\n" in data or b"\x00" in data:
        return b"{%d}\r\n" % len(data) + data
    return b'"' + data.replace(b"\\", b"\\\\").replace(b'"', b'\\"') + b'"'


def _no(text_: str, code: str = "") -> bytes:
    prefix = f"({code}) " if code else ""
    return b"NO " + prefix.encode("ascii") + quoted(text_) + b"\r\n"


@dataclass
class ManageConnection:
    shared: Shared
    reader: asyncio.StreamReader
    writer: asyncio.StreamWriter
    tls: bool = False
    account_id: UUID | None = None
    failed_sign_ins: int = 0
    closing: bool = False

    async def send(self, data: bytes) -> None:
        self.writer.write(data)
        await self.writer.drain()

    def _limit(self) -> int:
        return self.shared.imap.sieve_max_script_bytes

    def literal_limit(self) -> int:
        """Before sign-in a literal is small, since no script can be sent yet."""
        if self.account_id is None:
            return PRE_AUTH_LITERAL_BYTES
        return SCRIPT_LITERAL_BYTES

    def command_timeout(self) -> float:
        if self.account_id is None:
            return PRE_AUTH_TIMEOUT_SECONDS
        return COMMAND_TIMEOUT_SECONDS

    def _plain_allowed(self) -> bool:
        return self.tls or self.shared.imap.imap_plain_login

    def capability(self) -> bytes:
        lines = [
            b'"IMPLEMENTATION" "mail server"',
            b'"SIEVE" ' + quoted(" ".join(SUPPORTED_EXTENSIONS)),
            b'"VERSION" "1.0"',
        ]
        if self._plain_allowed():
            lines.append(b'"SASL" "PLAIN"')
        if not self.tls and self.shared.tls_context is not None:
            lines.append(b'"STARTTLS"')
        return b"".join(line + b"\r\n" for line in lines)

    async def run(self) -> None:
        await self.send(self.capability() + b"OK\r\n")
        while not self.closing:
            try:
                text_, literals = await asyncio.wait_for(
                    read_text(self.reader, self._continue, self.literal_limit()),
                    self.command_timeout(),
                )
            except TimeoutError:
                await self.send(b'BYE "Timed out, so the connection closes"\r\n')
                return
            except ClientGone:
                return
            except ProtocolError as error:
                await self.send(_no(str(error)))
                return
            await self.dispatch(text_, literals)

    async def _continue(self) -> None:
        await self.send(b"")

    async def _tx[T](self, work: Callable[[AsyncSession], Awaitable[T]]) -> T:
        async with self.shared.sessions() as db:
            async with db.begin():
                return await work(db)

    async def _owned[T](self, work: Callable[[AsyncSession, UUID], Awaitable[T]]) -> T:
        if self.account_id is None:
            raise ProtocolError("log in first")
        account_id = self.account_id
        return await self._tx(lambda db: work(db, account_id))

    async def dispatch(self, line: str, literals: list[bytes]) -> None:
        tokens = tokens_of(line, literals)
        if not tokens or not isinstance(tokens[0], Atom):
            await self.send(_no("the command is not valid"))
            return
        name = str(tokens[0]).upper()
        args = tokens[1:]
        if self.account_id is None and name not in OPEN_COMMANDS:
            await self.send(_no("log in first"))
            return
        try:
            await self._route(name, args)
        except ScriptError as error:
            await self.send(_no(str(error), error.code))
        except (ProtocolError, accounts.AccountError) as error:
            await self.send(_no(str(error)))
        except Exception as error:
            # Only the kind of error is logged: its text can hold script text or hashes.
            logger.error("ManageSieve command %s failed: %s", name, type(error).__name__)
            await self.send(_no("the server could not do that now"))

    async def _route(self, name: str, args: list) -> None:
        if name == "CAPABILITY":
            await self.send(self.capability() + b"OK\r\n")
        elif name == "NOOP":
            await self.send(b"OK\r\n")
        elif name == "LOGOUT":
            await self.send(b'OK "Logout"\r\n')
            self.closing = True
        elif name == "STARTTLS":
            await self._starttls()
        elif name == "AUTHENTICATE":
            await self._authenticate(args)
        elif name == "LISTSCRIPTS":
            await self._list()
        elif name == "GETSCRIPT":
            await self._get(text(_one(args)))
        elif name == "PUTSCRIPT":
            await self._put(args)
        elif name == "DELETESCRIPT":
            await self._delete(args)
        elif name == "RENAMESCRIPT":
            await self._rename(args)
        elif name == "SETACTIVE":
            await self._activate(args)
        elif name == "CHECKSCRIPT":
            await self._check(args)
        elif name == "HAVESPACE":
            await self._have_space(args)
        else:
            raise ProtocolError("the command is not known")

    async def _starttls(self) -> None:
        if self.tls:
            raise ProtocolError("TLS is already on")
        if self.shared.tls_context is None:
            await self.send(_no("TLS is not set up on this server"))
            return
        if guard.has_buffered_input(self.reader):
            # Bytes sent before TLS starts must not be read as part of the encrypted session.
            await self.send(_no("send nothing after STARTTLS until TLS is on"))
            self.closing = True
            return
        await self.send(b'OK "Begin TLS negotiation now"\r\n')
        await self.writer.start_tls(self.shared.tls_context)
        self.tls = True

    async def _authenticate(self, args: list) -> None:
        if self.account_id is not None:
            raise ProtocolError("already logged in")
        if not args or text(args[0]).upper() != "PLAIN":
            await self.send(_no("that authentication method is not supported"))
            return
        if not self._plain_allowed():
            await self.send(_no("log in only after TLS is on", "ENCRYPT-NEEDED"))
            return
        if len(args) < 2:
            await self.send(_no("send the PLAIN initial response with AUTHENTICATE"))
            return
        try:
            parts = base64.b64decode(text(args[1]), validate=True).split(b"\x00")
            if len(parts) != 3:
                raise ValueError("the sign-in data has the wrong number of parts")
            user, secret = parts[1].decode("utf-8"), parts[2].decode("utf-8")
        except (ValueError, UnicodeDecodeError):
            await self.send(_no("the sign-in data is not valid"))
            return
        now = datetime.now(UTC)
        settings = self.shared.mail

        async def work(db: AsyncSession) -> UUID | None:
            account = await accounts.authenticate(db, user, secret, now, settings)
            return None if account is None else account.id

        found = await self._tx(work)
        if found is None:
            self.failed_sign_ins += 1
            await self.send(_no("authentication failed"))
            if self.failed_sign_ins >= MAX_FAILED_SIGN_INS:
                await self.send(b'BYE "too many failed sign-ins"\r\n')
                self.closing = True
            return
        self.account_id = found
        await self.send(b"OK\r\n")

    async def _list(self) -> None:
        rows = await self._owned(list_scripts)
        out = b""
        for name, active in rows:
            out += quoted(name) + (b" ACTIVE" if active else b"") + b"\r\n"
        await self.send(out + b"OK\r\n")

    async def _get(self, name: str) -> None:
        body = await self._owned(lambda db, acc: get_script(db, acc, name))
        data = body.encode("utf-8")
        await self.send(b"{%d}\r\n" % len(data) + data + b"\r\nOK\r\n")

    async def _put(self, args: list) -> None:
        if len(args) != 2:
            raise ProtocolError("PUTSCRIPT needs a name and a script")
        name = text(args[0])
        body = text(args[1])
        limit = self._limit()
        await self._owned(lambda db, acc: put_script(db, acc, name, body, limit))
        await self.send(b"OK\r\n")

    async def _delete(self, args: list) -> None:
        name = text(_one(args))
        await self._owned(lambda db, acc: delete_script(db, acc, name))
        await self.send(b"OK\r\n")

    async def _rename(self, args: list) -> None:
        if len(args) != 2:
            raise ProtocolError("RENAMESCRIPT needs two names")
        old, new = text(args[0]), text(args[1])
        await self._owned(lambda db, acc: rename_script(db, acc, old, new))
        await self.send(b"OK\r\n")

    async def _activate(self, args: list) -> None:
        name = text(_one(args))
        await self._owned(lambda db, acc: set_active(db, acc, name))
        await self.send(b"OK\r\n")

    async def _check(self, args: list) -> None:
        body = text(_one(args))
        try:
            check_text(body, self._limit())
        except ScriptError as error:
            await self.send(_no(str(error), error.code))
            return
        await self.send(b"OK\r\n")

    async def _have_space(self, args: list) -> None:
        if len(args) != 2:
            raise ProtocolError("HAVESPACE needs a name and a size")
        name = text(args[0])
        size = text(args[1])
        if not (size.isascii() and size.isdigit()):
            raise ProtocolError("HAVESPACE needs a size in bytes")
        check_name(name)
        if int(size) > self._limit():
            await self.send(_no("the script is larger than this server keeps", "QUOTA/MAXSIZE"))
            return
        await self.send(b"OK\r\n")


def _one(args: list) -> object:
    if len(args) != 1:
        raise ProtocolError("the command needs one argument")
    return args[0]


async def listen(shared: Shared, port: int, *, host: str) -> asyncio.Server:
    """Start the ManageSieve listener. It does not start TLS itself; STARTTLS upgrades it."""
    active: dict[str, int] = {}

    async def handle(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        peer = writer.get_extra_info("peername")
        ip = str(peer[0]) if peer else "unknown"
        if not guard.admit(
            active,
            ip,
            shared.imap.imap_max_connections,
            shared.imap.imap_max_connections_per_ip,
        ):
            writer.write(b'BYE "too many connections, try again later"\r\n')
            await _close(writer)
            return
        try:
            await ManageConnection(shared, reader, writer).run()
        except Exception as error:
            logger.error("ManageSieve connection failed: %s", type(error).__name__)
        finally:
            guard.release(active, ip)
            await _close(writer)

    return await asyncio.start_server(handle, host=host, port=port, limit=READER_LIMIT)


async def _close(writer: asyncio.StreamWriter) -> None:
    with contextlib.suppress(OSError, ssl.SSLError):
        writer.close()
        await writer.wait_closed()
