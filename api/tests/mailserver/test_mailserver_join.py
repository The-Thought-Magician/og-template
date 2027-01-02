"""The parts that the join added: the daily upkeep, the Sieve plan of a delivery, and the start of
the listeners. No network, no database and no clock: the sessions and the steps are fakes.
"""

import asyncio
import logging
from datetime import UTC, datetime
from typing import Never, cast
from uuid import UUID, uuid4

import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from app.mailserver import (
    accounts,
    housekeeping,
    imap_changes,
    receiving,
    sieve_run,
    spam,
    start,
    storage,
)
from app.mailserver.settings_imap import ImapSettings
from app.mailserver.settings_mail import MailserverSettings
from app.mailserver.tables_mail import MailAccount
from tests.mailserver.fakes import FakeSession, fake_session, fake_sessions

NOW = datetime(2027, 1, 1, 12, 0, tzinfo=UTC)


def local_target(address: str = "ada@example.test") -> receiving.Target:
    account = MailAccount(id=uuid4())
    return receiving.Target(accounts.Local(account), "example.test", address)


ENVELOPE = receiving.Envelope(
    ip="192.0.2.1", helo="mx.example", sender="bob@example.org", recipients=()
)


async def test_off_by_default_starts_nothing(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("MAILSERVER_ENABLED", raising=False)
    assert await start.begin(fake_sessions([])) is None


async def test_upkeep_runs_each_step_in_its_own_transaction(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    seen: list[str] = []

    async def greylist(session: AsyncSession, now: datetime, settings: MailserverSettings) -> None:
        seen.append("greylist")

    async def rate(session: AsyncSession, now: datetime) -> None:
        seen.append("rate")

    async def history(session: AsyncSession, now: datetime, days: int) -> int:
        seen.append(f"history:{days}")
        return 0

    monkeypatch.setattr(spam, "prune_greylist", greylist)
    monkeypatch.setattr(spam, "prune", rate)
    monkeypatch.setattr(imap_changes, "prune_history", history)
    made: list[FakeSession] = []
    imap = ImapSettings(expunge_history_days=7)
    await housekeeping.run_once(fake_sessions(made), MailserverSettings(), imap, NOW)
    assert seen == ["greylist", "rate", "history:7"]
    assert [session.commits for session in made] == [1, 1]


async def test_upkeep_stops_at_once_when_asked(monkeypatch: pytest.MonkeyPatch) -> None:
    called: list[str] = []

    async def greylist(session: AsyncSession, now: datetime, settings: MailserverSettings) -> None:
        called.append("greylist")

    monkeypatch.setattr(spam, "prune_greylist", greylist)
    stop = asyncio.Event()
    stop.set()
    await housekeeping.run(fake_sessions([]), MailserverSettings(), ImapSettings(), stop)
    assert called == []


async def test_upkeep_logs_only_the_kind_of_a_failure(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    stop = asyncio.Event()

    async def greylist(session: AsyncSession, now: datetime, settings: MailserverSettings) -> Never:
        stop.set()
        raise RuntimeError("the text of a message, with a hash")

    monkeypatch.setattr(spam, "prune_greylist", greylist)
    caplog.set_level(logging.ERROR, logger=housekeeping.log.name)
    await housekeeping.run(
        fake_sessions([]), MailserverSettings(), ImapSettings(), stop, clock=lambda: NOW
    )
    assert "mail upkeep failed: RuntimeError" in caplog.text
    assert "hash" not in caplog.text


async def test_plan_without_a_script_keeps_the_usual_folder(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def no_script(session: AsyncSession, account_id: UUID) -> None:
        return None

    monkeypatch.setattr(receiving.sieve_store, "active_body", no_script)
    plan = await receiving._plan(fake_session(), local_target(), ENVELOPE, b"raw", "Junk")
    assert plan.copies == [("Junk", ())]
    assert plan.redirects == [] and plan.reject is None


async def test_plan_of_a_forward_keeps_the_usual_folder() -> None:
    target = receiving.Target(accounts.Forward("far@example.net"), "example.test", "a@example.test")
    plan = await receiving._plan(fake_session(), target, ENVELOPE, b"raw", "INBOX")
    assert plan.copies == [("INBOX", ())]


async def test_broken_script_keeps_the_message_in_its_folder(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    async def script(session: AsyncSession, account_id: UUID) -> str:
        return "not a script"

    def broken(text: str, raw: bytes, envelope: receiving.Envelope) -> Never:
        raise sieve_run.SieveError("no")

    monkeypatch.setattr(receiving.sieve_store, "active_body", script)
    monkeypatch.setattr(receiving.sieve_run, "evaluate", broken)
    caplog.set_level(logging.WARNING, logger=receiving.log.name)
    plan = await receiving._plan(fake_session(), local_target(), ENVELOPE, b"raw", "INBOX")
    assert plan.copies == [("INBOX", ())]
    assert "sieve script skipped: SieveError" in caplog.text


async def test_script_reject_is_returned_and_nothing_is_kept(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def script(session: AsyncSession, account_id: UUID) -> str:
        return "reject"

    def refuse(text: str, raw: bytes, envelope: receiving.Envelope) -> sieve_run.Outcome:
        return sieve_run.Outcome(reject="no thanks")

    monkeypatch.setattr(receiving.sieve_store, "active_body", script)
    monkeypatch.setattr(receiving.sieve_run, "evaluate", refuse)
    plan = await receiving._plan(fake_session(), local_target(), ENVELOPE, b"raw", "INBOX")
    assert plan.reject == "no thanks"
    assert plan.copies == []


async def test_script_folders_fall_back_to_inbox_and_keep_junk(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def script(session: AsyncSession, account_id: UUID) -> str:
        return "script"

    def filed(text: str, raw: bytes, envelope: receiving.Envelope) -> sieve_run.Outcome:
        # An implicit keep (INBOX), a folder that is missing, and one that exists.
        return sieve_run.Outcome(
            stores=[("INBOX", ()), ("Missing", ("\\Seen",)), ("Lists", ())],
            redirects=["next@example.net"],
        )

    async def folder(session: AsyncSession, account_id: UUID, name: str) -> None:
        if name == "Missing":
            raise storage.StorageError("there is no folder with that name")
        return None

    monkeypatch.setattr(receiving.sieve_store, "active_body", script)
    monkeypatch.setattr(receiving.sieve_run, "evaluate", filed)
    monkeypatch.setattr(receiving.storage, "folder", folder)
    plan = await receiving._plan(fake_session(), local_target(), ENVELOPE, b"raw", "Junk")
    assert plan.copies == [("Junk", ()), ("INBOX", ("\\Seen",)), ("Lists", ())]
    assert plan.redirects == ["next@example.net"]


async def test_running_close_stops_tasks_then_listeners() -> None:
    order: list[str] = []
    stop = asyncio.Event()

    async def task() -> None:
        await stop.wait()
        order.append("task")

    class Server:
        def close(self) -> None:
            order.append("close")

        async def wait_closed(self) -> None:
            order.append("closed")

    server = cast(asyncio.Server, Server())
    running = start.Running(stop=stop, servers=[server], tasks=[asyncio.create_task(task())])
    await running.close()
    assert order == ["task", "close", "closed"]


async def test_a_listener_that_fails_closes_the_others(monkeypatch: pytest.MonkeyPatch) -> None:
    closed: list[str] = []

    class Server:
        def close(self) -> None:
            closed.append("closed")

        async def wait_closed(self) -> None:
            return None

    async def fine(server: object, port: int, *, host: str) -> asyncio.Server:
        return cast(asyncio.Server, Server())

    async def fails(server: object, port: int, *, host: str) -> Never:
        raise OSError("port in use")

    monkeypatch.setenv("MAILSERVER_ENABLED", "true")
    monkeypatch.setattr(start.smtpd, "listen", fine)
    monkeypatch.setattr(start, "imap_listen", fails)
    with pytest.raises(OSError):
        await start.begin(fake_sessions([]))
    assert closed == ["closed", "closed"]
