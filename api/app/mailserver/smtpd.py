"""The SMTP dialogue for both listeners: port 25 for mail from other servers (mode "mx"), and
ports 587 and 465 for signed-in clients (mode "submission").

Commands: EHLO, HELO, STARTTLS, AUTH (PLAIN and LOGIN, only after TLS), MAIL, RCPT, DATA, BDAT,
RSET, NOOP, VRFY, HELP and QUIT. Extensions: SIZE, 8BITMIME, SMTPUTF8, PIPELINING, DSN, CHUNKING,
STARTTLS and AUTH. Policy is in receiving.py (port 25) and submission.py (587 and 465). This file
only reads and writes lines, counts sizes and keeps the envelope. Each command uses its own
database session, and DATA uses one, so a client's wait never holds a lock.

Limits: a command line is 2048 bytes, a line of a message is 1 MiB, the wait for a line is
five minutes, and a whole connection lasts at most 30 minutes. There are at most
MAILSERVER_MAX_CONNECTIONS connections in all, and at most MAILSERVER_MAX_CONNECTIONS_PER_IP from
one address. After three failed logins on one connection, the connection is closed.
"""

import asyncio
import base64
import binascii
import logging
import re
import ssl
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.mailserver import accounts, guard, queue, receiving, submission
from app.mailserver.resolver import Lookup
from app.mailserver.settings_mail import MailserverSettings
from app.mailserver.tables_mail import MailAccount

log = logging.getLogger("app.mailserver")
MODE_MX = "mx"
MODE_SUBMISSION = "submission"
COMMAND_LIMIT = 2048
LINE_LIMIT = 1_048_576
TIMEOUT = 300.0
# A whole connection may last this long, so that a client cannot keep a slot by sending a line now
# and then.
SESSION_SECONDS = 30 * 60
# A sign-in answer is a password or a user name, so it gets the same limit as a command line.
ANSWER_LIMIT = COMMAND_LIMIT
# The same cap as submission.MAX_RECIPIENTS, for port 25 too.
MAX_RECIPIENTS = 100
MAX_FAILED_LOGINS = 3
NOTIFY = {"NEVER", "SUCCESS", "FAILURE", "DELAY"}
PATH = re.compile(r"(FROM|TO):\s*<([^<>]*)>\s*(.*)", re.IGNORECASE)


@dataclass
class Transaction:
    sender: str
    recipients: list[queue.Recipient] = field(default_factory=list)
    ret: str | None = None
    envid: str | None = None
    size: int = 0
    body: list[bytes] = field(default_factory=list)


def _params(text: str) -> dict[str, str]:
    """KEY=VALUE pairs after an address. Keys are upper case. A bare word gets an empty value."""
    out: dict[str, str] = {}
    for part in text.split():
        key, _, value = part.partition("=")
        out[key.upper()] = value
    return out


def _is_line(line: bytes) -> bool:
    """A line that ends in CRLF and has no other CR or LF inside it.

    A bare LF or CR inside DATA is how SMTP smuggling works: one server ends the message there and
    another takes the rest as new commands. Such a message is refused, not stored.
    """
    return line.endswith(b"\r\n") and b"\r" not in line[:-2] and b"\n" not in line[:-2]


def make_context(settings: MailserverSettings) -> ssl.SSLContext | None:
    """The TLS context from the certificate and key files. None when either is missing."""
    if not settings.tls_cert_file or not settings.tls_key_file:
        return None
    context = ssl.create_default_context(ssl.Purpose.CLIENT_AUTH)
    context.minimum_version = ssl.TLSVersion.TLSv1_2
    context.load_cert_chain(settings.tls_cert_file, settings.tls_key_file)
    return context


class Connection:
    """One client. Lines in, replies out, with the envelope kept between the commands."""

    def __init__(
        self, server: "Server", reader: asyncio.StreamReader, writer: asyncio.StreamWriter, ip: str
    ) -> None:
        self.server = server
        self.reader = reader
        self.writer = writer
        self.ip = ip
        self.helo = ""
        self.tls = server.implicit_tls
        self.account: MailAccount | None = None
        self.tx: Transaction | None = None
        self.failed_logins = 0
        self.deadline: float | None = None
        self.over = False

    @property
    def settings(self) -> MailserverSettings:
        return self.server.settings

    @property
    def now(self) -> datetime:
        return self.server.clock()

    async def reply(self, code: int, text: str) -> None:
        self.writer.write(f"{code} {text}\r\n".encode())
        await self.writer.drain()

    async def _lines(self, code: int, lines: list[str]) -> None:
        for index, text in enumerate(lines):
            sep = " " if index == len(lines) - 1 else "-"
            self.writer.write(f"{code}{sep}{text}\r\n".encode())
        await self.writer.drain()

    async def _read(self) -> bytes | None:
        """One line, or None when the client is gone, too slow, or past the whole-session limit.

        After a None the session is over, so no later read waits for the line limit again.
        """
        if self.over:
            return None
        timeout = TIMEOUT
        if self.deadline is not None:
            left = self.deadline - asyncio.get_running_loop().time()
            if left <= 0:
                self.over = True
                return None
            timeout = min(TIMEOUT, left)
        try:
            return await asyncio.wait_for(self.reader.readline(), timeout)
        except (TimeoutError, ValueError, asyncio.LimitOverrunError, ConnectionError):
            self.over = True
            return None

    async def run(self) -> None:
        self.deadline = asyncio.get_running_loop().time() + SESSION_SECONDS
        await self.reply(220, f"{self.settings.hostname} ESMTP ready")
        while True:
            line = await self._read()
            if not line:
                return
            if len(line) > COMMAND_LIMIT:
                await self.reply(500, "5.5.2 the command line is too long")
                return
            text = line.rstrip(b"\r\n").decode("utf-8", "replace")
            verb, _, rest = text.partition(" ")
            verb = verb.upper()
            if verb == "QUIT":
                await self.reply(221, "2.0.0 goodbye")
                return
            handler = self._handlers().get(verb)
            if handler is None:
                await self.reply(500, "5.5.1 the command is not known here")
                continue
            if not await handler(rest.strip()):
                return

    def _handlers(self) -> dict[str, Callable[[str], Awaitable[bool]]]:
        return {
            "EHLO": self.ehlo,
            "HELO": self.helo_cmd,
            "STARTTLS": self.starttls,
            "AUTH": self.auth,
            "MAIL": self.mail,
            "RCPT": self.rcpt,
            "DATA": self.data,
            "BDAT": self.bdat,
            "RSET": self.rset,
            "NOOP": self.noop,
            "VRFY": self.vrfy,
            "HELP": self.help_cmd,
        }

    def _can_submit(self) -> bool:
        return self.server.mode == MODE_SUBMISSION

    async def ehlo(self, rest: str) -> bool:
        return await self._hello(rest, extended=True)

    async def helo_cmd(self, rest: str) -> bool:
        return await self._hello(rest, extended=False)

    async def _hello(self, rest: str, extended: bool) -> bool:
        # The name goes into Received headers, so a space or a control character is refused.
        if not rest or len(rest) > 255 or guard.has_control(rest):
            await self.reply(501, "5.5.4 the name is missing or too long")
            return True
        self.helo = rest
        self.tx = None
        if not extended:
            await self.reply(250, self.settings.hostname)
            return True
        lines = [
            self.settings.hostname,
            f"SIZE {self.settings.max_message_bytes}",
            "8BITMIME",
            "SMTPUTF8",
        ]
        lines += ["PIPELINING", "DSN", "CHUNKING", "ENHANCEDSTATUSCODES"]
        if not self.tls and self.server.tls_context is not None:
            lines.append("STARTTLS")
        if self._can_submit() and self.tls:
            lines.append("AUTH PLAIN LOGIN")
        await self._lines(250, lines)
        return True

    async def starttls(self, rest: str) -> bool:
        if self.tls or self.server.tls_context is None or rest:
            await self.reply(
                454 if self.server.tls_context is None else 503, "4.7.0 TLS is not available now"
            )
            return True
        if guard.has_buffered_input(self.reader):
            # Bytes that came before the TLS handshake must not be read as part of the session.
            await self.reply(
                503, "5.5.1 nothing may follow STARTTLS before TLS is on, so the connection closes"
            )
            return False
        await self.reply(220, "2.0.0 ready to start TLS")
        try:
            await self.writer.start_tls(self.server.tls_context)
        except (ssl.SSLError, OSError, ConnectionError):
            return False
        self.tls = True
        self.helo = ""
        self.tx = None
        self.account = None
        return True

    async def auth(self, rest: str) -> bool:
        if not self._can_submit() or not self.tls:
            await self.reply(503, "5.5.1 authentication needs TLS on a submission port")
            return True
        if self.account is not None:
            await self.reply(503, "5.5.1 already signed in")
            return True
        mechanism, _, initial = rest.partition(" ")
        mechanism = mechanism.upper()
        if mechanism == "PLAIN":
            token = initial.strip() if initial.strip() else await self._prompt("")
            if token is None:
                return True
            user, password = _plain(token)
        elif mechanism == "LOGIN":
            user_token = initial.strip() if initial.strip() else await self._prompt("VXNlcm5hbWU6")
            if user_token is None:
                return True
            password_token = await self._prompt("UGFzc3dvcmQ6")
            if password_token is None:
                return True
            user, password = _decode(user_token), _decode(password_token)
        else:
            await self.reply(504, "5.5.4 that authentication method is not supported")
            return True
        if user is None or password is None:
            await self.reply(501, "5.5.2 the sign-in data is not valid")
            return True
        account = await self._sign_in(user, password)
        if account is None:
            self.failed_logins += 1
            await self.reply(535, "5.7.8 the user name or password is wrong")
            return self.failed_logins < MAX_FAILED_LOGINS
        self.account = account
        await self.reply(235, "2.7.0 signed in")
        return True

    async def _prompt(self, challenge: str) -> str | None:
        """Send a 334 challenge and read the answer. None means the client cancelled or sent too
        much."""
        await self.reply(334, challenge)
        line = await self._read()
        if not line:
            return None
        if len(line) > ANSWER_LIMIT:
            # Before sign-in a client may not send a megabyte as a password.
            await self.reply(501, "5.0.0 the sign-in answer is too long")
            return None
        answer = line.rstrip(b"\r\n").decode("utf-8", "replace")
        if answer == "*":
            await self.reply(501, "5.0.0 sign-in cancelled")
            return None
        return answer

    async def _sign_in(self, user: str, password: str) -> MailAccount | None:
        async with self.server.sessions() as session:
            account = await accounts.authenticate(session, user, password, self.now, self.settings)
            await session.commit()
        return account

    async def mail(self, rest: str) -> bool:
        if not self.helo:
            await self.reply(503, "5.5.1 say hello first")
            return True
        if self.tx is not None:
            await self.reply(503, "5.5.1 a sender is already given")
            return True
        if self._can_submit() and self.account is None:
            await self.reply(530, "5.7.0 sign in first")
            return True
        match = PATH.fullmatch(rest)
        if not match or match.group(1).upper() != "FROM":
            await self.reply(501, "5.5.4 use MAIL FROM:<address>")
            return True
        if guard.has_control(match.group(2)):
            await self.reply(501, "5.1.7 the sender address has a character that is not allowed")
            return True
        sender, params = match.group(2).strip(), _params(match.group(3))
        if not await self._sender_params(sender, params):
            return True
        # ESMTP keywords are not case-sensitive (RFC 5321 section 2.4), so RET=hdrs is HDRS.
        ret = params["RET"].upper() if "RET" in params else None
        self.tx = Transaction(sender=sender, ret=ret, envid=params.get("ENVID"))
        await self.reply(250, "2.1.0 sender accepted")
        return True

    async def _sender_params(self, sender: str, params: dict[str, str]) -> bool:
        if (
            "SIZE" in params
            and params["SIZE"].isdecimal()
            and int(params["SIZE"]) > self.settings.max_message_bytes
        ):
            await self.reply(552, "5.3.4 the message is larger than this server allows")
            return False
        ret = params.get("RET", "FULL").upper()
        body = params.get("BODY", "7BIT").upper()
        if ret not in ("FULL", "HDRS") or body not in ("7BIT", "8BITMIME"):
            await self.reply(555, "5.5.4 that parameter is not supported")
            return False
        if sender and "@" not in sender:
            await self.reply(501, "5.1.7 the sender address is not valid")
            return False
        if self._can_submit() and self.account is not None:
            async with self.server.sessions() as session:
                refused = await submission.check_sender(session, self.account, sender)
            if refused is not None:
                await self.reply(refused.code, refused.text)
                return False
        return True

    async def rcpt(self, rest: str) -> bool:
        if self.tx is None:
            await self.reply(503, "5.5.1 give the sender first")
            return True
        match = PATH.fullmatch(rest)
        if not match or match.group(1).upper() != "TO" or not match.group(2).strip():
            await self.reply(501, "5.1.3 use RCPT TO:<address>")
            return True
        if guard.has_control(match.group(2)):
            await self.reply(501, "5.1.3 the recipient address has a character that is not allowed")
            return True
        address, params = match.group(2).strip(), _params(match.group(3))
        if self._can_submit():
            return await self._submission_rcpt(address, params)
        if len(self.tx.recipients) >= MAX_RECIPIENTS:
            # Port 25 looks each recipient up, so the count is capped before any lookup.
            await self.reply(452, "4.5.3 too many recipients in this message")
            return True
        if params:
            await self.reply(555, "5.5.4 that parameter is not supported")
            return True
        async with self.server.sessions() as session:
            refused = await receiving.check_recipient(
                session, self.settings, self.ip, self.tx.sender, address, self.now
            )
        if refused is not None:
            await self.reply(refused.code, refused.text)
            return True
        self.tx.recipients.append(queue.Recipient(address))
        await self.reply(250, "2.1.5 recipient accepted")
        return True

    async def _submission_rcpt(self, address: str, params: dict[str, str]) -> bool:
        assert self.tx is not None
        refused = await submission.check_recipient(address, len(self.tx.recipients))
        notify = _notify(params["NOTIFY"]) if "NOTIFY" in params else None
        if refused is None and (set(params) - {"NOTIFY", "ORCPT"}):
            refused = submission.Reply(555, "5.5.4 that parameter is not supported")
        if refused is None and "NOTIFY" in params and notify is None:
            refused = submission.Reply(555, "5.5.4 the NOTIFY value is not known")
        if refused is not None:
            await self.reply(refused.code, refused.text)
            return True
        self.tx.recipients.append(queue.Recipient(address, notify, params.get("ORCPT") or None))
        await self.reply(250, "2.1.5 recipient accepted")
        return True

    async def data(self, rest: str) -> bool:
        if self.tx is None or not self.tx.recipients or rest:
            await self.reply(503, "5.5.1 give a sender and a recipient first")
            return True
        await self.reply(354, "end data with <CRLF>.<CRLF>")
        lines: list[bytes] = []
        size = 0
        too_big = False
        bare = False
        while True:
            line = await self._read()
            if not line:
                return False
            if line == b".\r\n":
                break
            size += len(line)
            if size > self.settings.max_message_bytes:
                too_big = True
                lines = []
            if not _is_line(line):
                # Keep reading to the end, so that the client is answered once, then refused.
                bare = True
                continue
            if line.startswith(b"."):
                line = line[1:]
            if not too_big:
                lines.append(line)
        if bare:
            await self.reply(
                554, "5.6.0 a message may not have a bare line feed or carriage return"
            )
            self.tx = None
            return True
        if too_big:
            await self.reply(552, "5.3.4 the message is larger than this server allows")
            self.tx = None
            return True
        await self._finish(b"".join(lines))
        return True

    async def bdat(self, rest: str) -> bool:
        if self.tx is None or not self.tx.recipients:
            await self.reply(503, "5.5.1 give a sender and a recipient first")
            return True
        parts = rest.split()
        if not parts or not parts[0].isdecimal():
            await self.reply(501, "5.5.4 BDAT needs a size")
            return False
        length = int(parts[0])
        last = len(parts) > 1 and parts[1].upper() == "LAST"
        if self.tx.size + length > self.settings.max_message_bytes:
            await self.reply(552, "5.3.4 the message is larger than this server allows")
            self.tx = None
            return False
        try:
            chunk = await asyncio.wait_for(self.reader.readexactly(length), TIMEOUT)
        except (TimeoutError, asyncio.IncompleteReadError, ConnectionError):
            return False
        self.tx.body.append(chunk)
        self.tx.size += length
        if not last:
            await self.reply(250, f"2.0.0 {length} bytes received")
            return True
        await self._finish(b"".join(self.tx.body))
        return True

    async def _finish(self, raw: bytes) -> None:
        """Run the policy for the whole message, then answer. Only the 250 makes the client forget
        it."""
        tx = self.tx
        assert tx is not None
        self.tx = None
        async with self.server.sessions() as session:
            if self._can_submit():
                assert self.account is not None
                request = submission.Request(
                    sender=tx.sender,
                    recipients=tuple(tx.recipients),
                    ret=tx.ret,
                    envid=tx.envid,
                    client_name=self.helo,
                )
                result = await submission.accept(
                    session, self.settings, self.account, request, raw, self.now
                )
            else:
                envelope = receiving.Envelope(
                    ip=self.ip,
                    helo=self.helo,
                    sender=tx.sender,
                    recipients=tuple(item.address for item in tx.recipients),
                )
                result = await receiving.accept_data(
                    session, self.settings, self.server.lookup, envelope, raw, self.now
                )
            if result.code // 100 == 2:
                await session.commit()
            else:
                await session.rollback()
        await self.reply(result.code, result.text)

    async def rset(self, rest: str) -> bool:
        self.tx = None
        await self.reply(250, "2.0.0 reset")
        return True

    async def noop(self, rest: str) -> bool:
        await self.reply(250, "2.0.0 ok")
        return True

    async def vrfy(self, rest: str) -> bool:
        await self.reply(252, "2.1.5 cannot verify addresses, but will try to deliver")
        return True

    async def help_cmd(self, rest: str) -> bool:
        await self.reply(214, "2.0.0 see RFC 5321")
        return True


def _notify(value: str) -> str | None:
    """NOTIFY is NEVER alone, or a list of SUCCESS, FAILURE and DELAY. None when it is not valid."""
    words = set(value.upper().split(",")) if value else set()
    if not words or not words <= NOTIFY:
        return None
    if "NEVER" in words and len(words) > 1:
        return None
    return ",".join(sorted(words))


def _decode(token: str) -> str | None:
    try:
        return base64.b64decode(token, validate=True).decode("utf-8")
    except (binascii.Error, UnicodeDecodeError, ValueError):
        return None


def _plain(token: str) -> tuple[str | None, str | None]:
    """AUTH PLAIN: base64 of authzid NUL authcid NUL password."""
    decoded = _decode(token)
    if decoded is None:
        return None, None
    parts = decoded.split("\x00")
    if len(parts) != 3 or (parts[0] and parts[0] != parts[1]):
        return None, None
    return parts[1], parts[2]


@dataclass
class Server:
    """Everything one listener needs. Built once, and each connection gets a Connection."""

    sessions: async_sessionmaker[AsyncSession]
    settings: MailserverSettings
    lookup: Lookup
    mode: str
    tls_context: ssl.SSLContext | None
    implicit_tls: bool = False
    clock: Callable[[], datetime] = lambda: datetime.now(UTC)
    active: dict[str, int] = field(default_factory=dict)

    async def handle(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        peer = writer.get_extra_info("peername")
        ip = str(peer[0]) if peer else "unknown"
        if not guard.admit(
            self.active, ip, self.settings.max_connections, self.settings.max_connections_per_ip
        ):
            writer.write(b"421 4.7.0 too many connections, try again later\r\n")
            writer.close()
            return
        try:
            await Connection(self, reader, writer, ip).run()
        except (ConnectionError, asyncio.IncompleteReadError):
            pass
        except Exception as error:
            # Only the kind of error is logged: its text can hold message bytes or hashes.
            log.error("mail connection failed: %s", type(error).__name__)
        finally:
            guard.release(self.active, ip)
            writer.close()


async def listen(
    server: Server, port: int, *, host: str, implicit_tls: bool = False
) -> asyncio.Server:
    """Start one listener. Port 465 uses implicit TLS, and the others use STARTTLS when it is
    set."""
    if implicit_tls and server.tls_context is None:
        # Without a certificate the port would carry a password in plain text, so it does not start.
        raise ValueError("port 465 needs MAILSERVER_TLS_CERT_FILE and MAILSERVER_TLS_KEY_FILE")
    ssl_arg = server.tls_context if implicit_tls else None
    return await asyncio.start_server(
        server.handle, host=host, port=port, ssl=ssl_arg, limit=LINE_LIMIT
    )
