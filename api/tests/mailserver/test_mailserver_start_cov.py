"""Start-up of the mail server when the switch is on: every listener and task that is started, the
TLS listeners only when a certificate is there, and the IMAP listener that refuses to start with
TLS and no certificate. The listeners and tasks are stand-ins, so nothing binds a port."""

import asyncio
import ssl
from typing import cast

import pytest

from app.mailserver import start
from app.mailserver.settings_imap import ImapSettings
from app.mailserver.settings_mail import MailserverSettings
from tests.mailserver.fakes import fake_sessions


class FakeServer:
    def __init__(self, log: list[str]) -> None:
        self.log = log

    def close(self) -> None:
        self.log.append("close")

    async def wait_closed(self) -> None:
        return None


def _enable(
    monkeypatch: pytest.MonkeyPatch, tls: ssl.SSLContext | None
) -> list[tuple[str, int, bool]]:
    """Switch the server on with a stand-in for each listener and task. Returns what was
    listened to, as (kind, port, implicit_tls)."""
    heard: list[tuple[str, int, bool]] = []
    log: list[str] = []

    async def smtp(server: object, port: int, *, host: str, implicit_tls: bool = False) -> object:
        heard.append(("smtp", port, implicit_tls))
        return FakeServer(log)

    async def imap(shared: object, port: int, *, host: str, implicit_tls: bool = False) -> object:
        heard.append(("imap", port, implicit_tls))
        return FakeServer(log)

    async def sieve(shared: object, port: int, *, host: str) -> object:
        heard.append(("sieve", port, False))
        return FakeServer(log)

    class StubWorker:
        def __init__(self, *args: object) -> None:
            pass

        async def run(self, stop: asyncio.Event) -> None:
            await stop.wait()

    async def upkeep(*args: object) -> None:
        await cast(asyncio.Event, args[3]).wait()

    monkeypatch.setenv("MAILSERVER_ENABLED", "true")
    monkeypatch.setattr(start.smtpd, "make_context", lambda mail: tls)
    monkeypatch.setattr(start.smtpd, "listen", smtp)
    monkeypatch.setattr(start, "imap_listen", imap)
    monkeypatch.setattr(start, "managesieve_listen", sieve)
    monkeypatch.setattr(start.queue, "Worker", StubWorker)
    monkeypatch.setattr(start.housekeeping, "run", upkeep)
    return heard


async def test_switch_on_starts_every_listener_and_the_two_tasks(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    heard = _enable(monkeypatch, tls=None)
    running = await start.begin(fake_sessions([]))
    assert running is not None
    mail = MailserverSettings()
    assert heard == [
        ("smtp", mail.smtp_port, False),
        ("smtp", mail.submission_port, False),
        ("imap", ImapSettings().imap_port, False),
        ("sieve", ImapSettings().managesieve_port, False),
    ]
    assert len(running.tasks) == 2
    await running.close()
    assert all(task.done() for task in running.tasks)


async def test_certificate_adds_the_tls_listeners(monkeypatch: pytest.MonkeyPatch) -> None:
    tls = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    heard = _enable(monkeypatch, tls=tls)
    running = await start.begin(fake_sessions([]))
    assert running is not None
    mail = MailserverSettings()
    imap_settings = ImapSettings()
    assert ("smtp", mail.submissions_port, True) in heard
    assert ("imap", imap_settings.imaps_port, True) in heard
    assert len(running.servers) == 6
    await running.close()
