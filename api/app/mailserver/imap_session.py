"""One IMAP connection: its state, the routing of each command, and the replies.

The states are not authenticated, authenticated, and selected (a folder is open). Every command
runs in its own transaction, and its replies are built before the commit. A refusal from the
storage is a NO with the plain sentence, a syntax problem is a BAD, and a database error is a NO
that does not show its cause. Commands that the state does not allow get a BAD.
"""

import asyncio
import base64
import logging
import ssl
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.mailserver import (
    accounts,
    guard,
    imap_changes,
    imap_idle,
    imap_mailbox,
    imap_messages,
    storage,
)
from app.mailserver.imap_mailbox import Selected, word
from app.mailserver.imap_wire import (
    ClientGone,
    Command,
    ProtocolError,
    Result,
    read_command,
    read_line,
    tagged,
    text,
    untagged,
)
from app.mailserver.settings_imap import ImapSettings
from app.mailserver.settings_mail import MailserverSettings
from app.mailserver.tables_mail import MailAccount

logger = logging.getLogger(__name__)

CAPABILITIES = (
    "IMAP4rev2",
    "ENABLE",
    "ID",
    "NAMESPACE",
    "UNSELECT",
    "IDLE",
    "MOVE",
    "UIDPLUS",
    "CONDSTORE",
    "QRESYNC",
    "ESEARCH",
    "LIST-EXTENDED",
    "LIST-STATUS",
    "SPECIAL-USE",
    "LITERAL+",
    "SASL-IR",
    "QUOTA",
    "QUOTA=RES-STORAGE",
)
MAILBOX_WORK = ("LIST", "LSUB", "STATUS", "CREATE", "DELETE", "RENAME", "SUBSCRIBE")
MAILBOX_WORK += ("UNSUBSCRIBE", "APPEND", "GETQUOTA", "GETQUOTAROOT")
MESSAGE_WORK = ("FETCH", "STORE", "SEARCH", "COPY", "MOVE", "EXPUNGE")
UID_WORK = ("FETCH", "STORE", "SEARCH", "COPY", "MOVE", "EXPUNGE")
COMMAND_TIMEOUT_SECONDS = 30 * 60
# Before sign-in a client gets two minutes per command and a literal of 4 KB, which is enough for
# LOGIN.
PRE_AUTH_TIMEOUT_SECONDS = 2 * 60
PRE_AUTH_LITERAL_BYTES = 4096
MAX_FAILED_SIGN_INS = 3
OVERQUOTA = "the mailbox is full"


@dataclass
class Shared:
    """What every connection of the server uses. Built once by the listener."""

    sessions: async_sessionmaker
    mail: MailserverSettings
    imap: ImapSettings
    tls_context: ssl.SSLContext | None


@dataclass
class Connection:
    shared: Shared
    reader: asyncio.StreamReader
    writer: asyncio.StreamWriter
    tls: bool = False
    account_id: UUID | None = None
    selected: Selected | None = None
    enabled: set[str] = field(default_factory=set)
    failed_sign_ins: int = 0
    closing: bool = False

    @property
    def mail(self) -> MailserverSettings:
        return self.shared.mail

    @property
    def imap(self) -> ImapSettings:
        return self.shared.imap

    @property
    def sessions(self) -> async_sessionmaker:
        return self.shared.sessions

    async def send(self, data: bytes) -> None:
        self.writer.write(data)
        await self.writer.drain()

    async def run(self) -> None:
        await self.send(self._greeting())
        while not self.closing:
            try:
                cmd = await asyncio.wait_for(
                    read_command(self.reader, self._continue, self.literal_limit()),
                    self.command_timeout(),
                )
            except TimeoutError:
                await self.send(untagged(b"BYE", b"Timed out, so the connection closes"))
                return
            except ClientGone:
                return
            except ProtocolError as error:
                await self.send(untagged(b"BAD", str(error).encode("utf-8")))
                return
            try:
                await self.dispatch(cmd)
            except ClientGone:
                return

    async def _continue(self) -> None:
        await self.send(b"+ Ready for literal data\r\n")

    def literal_limit(self) -> int:
        """The largest literal a command may carry now. Before sign-in it is small."""
        if self.account_id is None:
            return PRE_AUTH_LITERAL_BYTES
        return self.imap.imap_max_literal_bytes

    def command_timeout(self) -> float:
        """How long a client may take to send one command. Before sign-in it is short."""
        if self.account_id is None:
            return PRE_AUTH_TIMEOUT_SECONDS
        return COMMAND_TIMEOUT_SECONDS

    def _greeting(self) -> bytes:
        return untagged(b"OK", b"[CAPABILITY " + self.capability() + b"]", b"IMAP4rev2 ready")

    def capability(self) -> bytes:
        words: list[str] = list(CAPABILITIES)
        if not self.tls and self.shared.tls_context is not None:
            words.append("STARTTLS")
        if self.tls or self.imap.imap_plain_login:
            words.append("AUTH=PLAIN")
        else:
            words.append("LOGINDISABLED")
        return " ".join(words).encode("ascii")

    def _plain_allowed(self) -> bool:
        return self.tls or self.imap.imap_plain_login

    async def _tx[T](self, work: Callable[[AsyncSession], Awaitable[T]]) -> T:
        async with self.sessions() as db:
            async with db.begin():
                return await work(db)

    async def _account_tx[T](self, work: Callable[[AsyncSession, MailAccount], Awaitable[T]]) -> T:
        """Run `work(db, account)` in one transaction, with the signed-in account."""
        if self.account_id is None:
            raise ProtocolError("log in first")
        account_id = self.account_id

        async def inner(db: AsyncSession) -> T:
            account = await db.get(MailAccount, account_id)
            if account is None:
                raise storage.StorageError("the mailbox does not exist")
            return await work(db, account)

        return await self._tx(inner)

    def _need_folder(self) -> Selected:
        if self.selected is None:
            raise ProtocolError("select a folder first")
        return self.selected

    async def dispatch(self, cmd: Command) -> None:
        try:
            await self._route(cmd)
        except (storage.StorageError, accounts.AccountError) as error:
            code = "OVERQUOTA" if str(error) == OVERQUOTA else ""
            await self.send(tagged(cmd.tag, "NO", str(error), code))
        except ProtocolError as error:
            await self.send(tagged(cmd.tag, "BAD", str(error)))
        except ClientGone:
            raise
        except Exception as error:
            # Only the kind of error is logged: its text can hold message bytes or hashes.
            logger.error("IMAP command %s failed: %s", cmd.name, type(error).__name__)
            await self.send(tagged(cmd.tag, "NO", "the server could not do that now"))

    async def _route(self, cmd: Command) -> None:
        name, args, uid = cmd.name, cmd.args, False
        if name == "UID":
            if not args or not isinstance(args[0], str):
                raise ProtocolError("UID needs a command")
            name = str(args[0]).upper()
            args = args[1:]
            uid = True
            if name not in UID_WORK:
                raise ProtocolError(f"UID cannot be used with {name}")
        tag = cmd.tag
        if name == "CAPABILITY":
            await self.send(untagged(b"CAPABILITY", self.capability()))
            return await self._done(tag, name)
        if name == "NOOP" or name == "CHECK":
            return await self._done(tag, name)
        if name == "LOGOUT":
            await self.send(untagged(b"BYE", b"logging out"))
            await self.send(tagged(tag, "OK", "LOGOUT completed"))
            self.closing = True
            return None
        if name == "STARTTLS":
            return await self._starttls(tag)
        if name == "LOGIN":
            return await self._login(tag, args)
        if name == "AUTHENTICATE":
            return await self._authenticate(tag, args)
        if self.account_id is None:
            raise ProtocolError("log in first")
        if name == "ENABLE":
            return await self._enable(tag, args)
        if name == "ID":
            await self.send(untagged(b"ID", b"NIL"))
            return await self._done(tag, name)
        if name == "NAMESPACE":
            await self.send(untagged(b"NAMESPACE", b'(("" "/")) NIL NIL'))
            return await self._done(tag, name)
        if name in ("SELECT", "EXAMINE"):
            return await self._select(tag, args, read_only=name == "EXAMINE")
        if name in ("CLOSE", "UNSELECT"):
            return await self._leave(tag, name, expunge=name == "CLOSE")
        if name == "IDLE":
            return await self._idle(tag)
        if name in MAILBOX_WORK:
            return await self._reply(
                tag, name, await self._account_tx(self._mailbox_work(name, args))
            )
        if name in MESSAGE_WORK:
            work = self._message_work(name, args, uid, tag)
            return await self._reply(tag, name, await self._account_tx(work))
        raise ProtocolError(f"the command {name} is not known")

    async def _done(self, tag: str, name: str) -> None:
        await self.send(tagged(tag, "OK", f"{name} completed"))

    async def _reply(self, tag: str, name: str, result: Result) -> None:
        await self.send(
            b"".join(result.lines) + tagged(tag, "OK", f"{name} completed", result.code)
        )

    async def _starttls(self, tag: str) -> None:
        if self.tls:
            raise ProtocolError("TLS is already on")
        if self.account_id is not None:
            raise ProtocolError("TLS must start before the log in")
        if self.shared.tls_context is None:
            await self.send(tagged(tag, "NO", "TLS is not set up on this server"))
            return
        if guard.has_buffered_input(self.reader):
            # Bytes sent before TLS starts must not be read as part of the encrypted session.
            await self.send(tagged(tag, "BAD", "send nothing after STARTTLS until TLS is on"))
            self.closing = True
            return
        await self.send(tagged(tag, "OK", "Begin TLS negotiation now"))
        await self.writer.start_tls(self.shared.tls_context)
        self.tls = True

    async def _login(self, tag: str, args: list) -> None:
        if self.account_id is not None:
            raise ProtocolError("already logged in")
        if not self._plain_allowed():
            await self.send(tagged(tag, "NO", "log in only after TLS is on", "PRIVACYREQUIRED"))
            return
        if len(args) != 2:
            raise ProtocolError("LOGIN needs a name and a password")
        await self._sign_in(tag, text(args[0]), text(args[1]), "LOGIN")

    async def _authenticate(self, tag: str, args: list) -> None:
        if self.account_id is not None:
            raise ProtocolError("already logged in")
        if not args or text(args[0]).upper() != "PLAIN":
            await self.send(tagged(tag, "NO", "that authentication method is not supported"))
            return
        if not self._plain_allowed():
            await self.send(tagged(tag, "NO", "log in only after TLS is on", "PRIVACYREQUIRED"))
            return
        if len(args) > 1:
            initial = text(args[1])
        else:
            await self.send(b"+ \r\n")
            initial = (await read_line(self.reader))[:-2].decode("ascii", "replace")
        if initial == "*":
            await self.send(tagged(tag, "BAD", "authentication was cancelled"))
            return
        if initial == "=":
            initial = ""
        try:
            parts = base64.b64decode(initial, validate=True).split(b"\x00")
            if len(parts) != 3:
                raise ValueError("the sign-in data has the wrong number of parts")
            user, secret = parts[1].decode("utf-8"), parts[2].decode("utf-8")
        except (ValueError, UnicodeDecodeError):
            await self.send(tagged(tag, "NO", "the sign-in data is not valid"))
            return
        await self._sign_in(tag, user, secret, "AUTHENTICATE")

    async def _sign_in(self, tag: str, user: str, secret: str, name: str) -> None:
        now = datetime.now(UTC)
        settings = self.mail

        async def work(db: AsyncSession) -> UUID | None:
            account = await accounts.authenticate(db, user, secret, now, settings)
            return None if account is None else account.id

        found = await self._tx(work)
        if found is None:
            self.failed_sign_ins += 1
            await self.send(
                tagged(tag, "NO", "the user name or password is not right", "AUTHENTICATIONFAILED")
            )
            if self.failed_sign_ins >= MAX_FAILED_SIGN_INS:
                await self.send(untagged(b"BYE", b"too many failed sign-ins"))
                self.closing = True
            return
        self.account_id = found
        self.failed_sign_ins = 0
        await self._done(tag, name)

    async def _enable(self, tag: str, args: list) -> None:
        names = {text(token).upper() for token in args}
        newly: list[str] = []
        if "QRESYNC" in names or "CONDSTORE" in names:
            if "CONDSTORE" not in self.enabled:
                self.enabled.add("CONDSTORE")
                newly.append("CONDSTORE")
        if "QRESYNC" in names and "QRESYNC" not in self.enabled:
            self.enabled.add("QRESYNC")
            newly.append("QRESYNC")
        if newly:
            await self.send(untagged(b"ENABLED", *[word_.encode("ascii") for word_ in newly]))
        await self._done(tag, "ENABLE")

    async def _select(self, tag: str, args: list, read_only: bool) -> None:
        name = "EXAMINE" if read_only else "SELECT"
        self.selected = None
        enabled = self.enabled

        def work(db: AsyncSession, account: MailAccount) -> Awaitable[Result]:
            return imap_mailbox.select_folder(db, account, args, read_only, enabled)

        result = await self._account_tx(work)
        self.selected = result.selected if isinstance(result.selected, Selected) else None
        await self._reply(tag, name, result)

    async def _leave(self, tag: str, name: str, expunge: bool) -> None:
        selected = self._need_folder()
        if expunge:
            await self._account_tx(
                lambda db, account: imap_changes.close_expunge(db, account.id, selected)
            )
        self.selected = None
        await self._done(tag, name)

    def _mailbox_work(
        self, name: str, args: list
    ) -> Callable[[AsyncSession, MailAccount], Awaitable[Result]]:
        selected = self.selected
        table = {
            "LIST": lambda db, acc: imap_mailbox.list_folders(db, acc, args, lsub=False),
            "LSUB": lambda db, acc: imap_mailbox.list_folders(db, acc, args, lsub=True),
            "STATUS": lambda db, acc: imap_mailbox.status(db, acc, args),
            "CREATE": lambda db, acc: imap_mailbox.create(db, acc, args),
            "DELETE": lambda db, acc: imap_mailbox.delete(db, acc, args, selected),
            "RENAME": lambda db, acc: imap_mailbox.rename(db, acc, args),
            "SUBSCRIBE": lambda db, acc: imap_mailbox.subscribe(db, acc, args, True),
            "UNSUBSCRIBE": lambda db, acc: imap_mailbox.subscribe(db, acc, args, False),
            "APPEND": lambda db, acc: imap_changes.append(db, acc.id, args),
            "GETQUOTA": lambda db, acc: imap_mailbox.getquota(db, acc, word(args, 0)),
            "GETQUOTAROOT": lambda db, acc: imap_mailbox.getquotaroot(db, acc, word(args, 0)),
        }
        return table[name]

    def _message_work(
        self, name: str, args: list, uid: bool, tag: str
    ) -> Callable[[AsyncSession, MailAccount], Awaitable[Result]]:
        selected = self._need_folder()
        if name == "EXPUNGE":
            if uid and not args:
                raise ProtocolError("UID EXPUNGE needs a set")
            spec = word(args, 0) if uid else None
            return lambda db, acc: imap_changes.expunge(db, acc.id, selected, spec)
        table = {
            "FETCH": lambda db, acc: imap_messages.fetch(db, acc.id, selected, args, uid),
            "STORE": lambda db, acc: imap_messages.store(db, acc.id, selected, args, uid),
            "SEARCH": lambda db, acc: imap_messages.search(db, selected, args, uid, tag),
            "COPY": lambda db, acc: imap_changes.copy(db, acc.id, selected, args, uid),
            "MOVE": lambda db, acc: imap_changes.move(db, acc.id, selected, args, uid),
        }
        return table[name]

    async def _idle(self, tag: str) -> None:
        if self.account_id is None:
            raise ProtocolError("log in first")
        folder = self.selected.folder_id if self.selected is not None else None
        watch = imap_idle.Watch(
            self.sessions, self.account_id, folder, qresync="QRESYNC" in self.enabled
        )
        await watch.start()
        await self.send(b"+ idling\r\n")
        await imap_idle.wait(
            self.reader,
            self.send,
            watch.changes,
            self.imap.imap_poll_seconds,
            self.imap.imap_idle_minutes * 60,
        )
        await self.send(tagged(tag, "OK", "IDLE terminated"))
