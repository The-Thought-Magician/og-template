"""Starts and stops our mail server with the app. Off unless MAILSERVER_ENABLED is true.

With it on, this starts the SMTP listeners (MX and submission; port 465 only with a
certificate), the IMAP and ManageSieve listeners (the TLS port only with a certificate), the
outbound worker and the daily upkeep. Every listener binds to MAILSERVER_HOST, which is
127.0.0.1 until the owner changes it.
"""

import asyncio
import ssl
from dataclasses import dataclass, field

from sqlalchemy.ext.asyncio import async_sessionmaker

from app.mailserver import housekeeping, queue, smtpd
from app.mailserver.imap_server import listen as imap_listen
from app.mailserver.imap_session import Shared
from app.mailserver.managesieve import listen as managesieve_listen
from app.mailserver.mta_sts import Sts
from app.mailserver.resolver import Lookup, Resolver, servers_from
from app.mailserver.settings_imap import ImapSettings
from app.mailserver.settings_mail import MailserverSettings


@dataclass
class Running:
    """What is running. `close` stops the tasks first, then the listeners."""

    stop: asyncio.Event
    servers: list[asyncio.Server] = field(default_factory=list)
    tasks: list[asyncio.Task] = field(default_factory=list)

    async def close(self) -> None:
        self.stop.set()
        for task in self.tasks:
            await task
        for server in self.servers:
            server.close()
            await server.wait_closed()


async def begin(sessions: async_sessionmaker) -> Running | None:
    """Start everything when the switch is on. Returns None when it is off."""
    mail = MailserverSettings()
    if not mail.enabled:
        return None
    imap = ImapSettings()
    lookup = Resolver(servers_from(mail.dns_servers))
    tls = smtpd.make_context(mail)
    running = Running(stop=asyncio.Event())
    try:
        await _listen_smtp(running, sessions, mail, lookup, tls)
        await _listen_imap(running, sessions, mail, imap, tls)
        running.tasks.append(
            asyncio.create_task(queue.Worker(sessions, mail, lookup, Sts(lookup)).run(running.stop))
        )
        running.tasks.append(
            asyncio.create_task(housekeeping.run(sessions, mail, imap, running.stop))
        )
    except Exception:
        # A listener that did not start stops the app at start, so the ones that did are closed.
        await running.close()
        raise
    return running


async def _listen_smtp(
    running: Running,
    sessions: async_sessionmaker,
    mail: MailserverSettings,
    lookup: Lookup,
    tls: ssl.SSLContext | None,
) -> None:
    def server(mode: str, implicit_tls: bool = False) -> smtpd.Server:
        return smtpd.Server(
            sessions=sessions,
            settings=mail,
            lookup=lookup,
            mode=mode,
            tls_context=tls,
            implicit_tls=implicit_tls,
        )

    running.servers.append(
        await smtpd.listen(server(smtpd.MODE_MX), mail.smtp_port, host=mail.host)
    )
    running.servers.append(
        await smtpd.listen(server(smtpd.MODE_SUBMISSION), mail.submission_port, host=mail.host)
    )
    if tls is not None:
        running.servers.append(
            await smtpd.listen(
                server(smtpd.MODE_SUBMISSION, implicit_tls=True),
                mail.submissions_port,
                host=mail.host,
                implicit_tls=True,
            )
        )


async def _listen_imap(
    running: Running,
    sessions: async_sessionmaker,
    mail: MailserverSettings,
    imap: ImapSettings,
    tls: ssl.SSLContext | None,
) -> None:
    shared = Shared(sessions=sessions, mail=mail, imap=imap, tls_context=tls)
    running.servers.append(await imap_listen(shared, imap.imap_port, host=mail.host))
    running.servers.append(await managesieve_listen(shared, imap.managesieve_port, host=mail.host))
    if tls is not None:
        running.servers.append(
            await imap_listen(shared, imap.imaps_port, host=mail.host, implicit_tls=True)
        )
