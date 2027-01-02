"""The outbound queue against the test database: where each recipient's mail goes, what is kept
for each result, when a retry is due, and which notices are sent. Remote delivery is a fake, so
no network is used.
"""

import asyncio
import secrets
import uuid
from datetime import UTC, datetime, timedelta
from uuid import UUID

import pytest
from fastapi import FastAPI
from sqlalchemy import select

from app.mailserver import accounts, queue, storage
from app.mailserver.delivery import Deferred, Delivered, Failed, Outcome
from app.mailserver.mta_sts import Sts
from app.mailserver.resolver import Lookup
from app.mailserver.settings_mail import MailserverSettings
from app.mailserver.tables_mail import MailOutbound
from tests.mailserver.fakes import FakeLookup

NOW = datetime(2027, 1, 1, tzinfo=UTC)
PASSWORD = "correct horse battery"
RAW = b"From: ann\r\nTo: bob\r\nDate: Tue, 01 Jan 2027 00:00:00 +0000\r\n\r\nhi\r\n"


def _settings(quota: int = 1_000_000) -> MailserverSettings:
    return MailserverSettings.model_validate(
        {"hostname": "mail.example.com", "account_quota_bytes": quota}
    )


async def _domain(app: FastAPI, quota: int = 1_000_000) -> tuple[str, dict[str, UUID]]:
    """A new domain with two mailboxes, ann and bob. Each test has its own domain."""
    domain = f"{secrets.token_hex(4)}.example"
    ids: dict[str, UUID] = {}
    async with app.state.sessions() as session:
        await accounts.add_domain(session, domain)
        for local in ("ann", "bob"):
            account = await accounts.create_account(
                session, f"{local}@{domain}", PASSWORD, _settings(quota)
            )
            ids[local] = account.id
        await session.commit()
    return domain, ids


def _worker(app: FastAPI, clock: datetime = NOW) -> queue.Worker:
    return queue.Worker(
        sessions=app.state.sessions,
        settings=_settings(),
        lookup=FakeLookup(),
        sts=Sts(FakeLookup()),
        clock=lambda: clock,
    )


async def _enqueue(
    app: FastAPI, sender_id: UUID, sender: str, recipients: list[queue.Recipient]
) -> list[UUID]:
    async with app.state.sessions() as session:
        rows = await queue.enqueue(
            session,
            account_id=sender_id,
            sender=sender,
            recipients=recipients,
            raw=RAW,
            ret=None,
            envid=None,
            now=NOW,
        )
        await session.commit()
        return [row.id for row in rows]


async def _row(app: FastAPI, row_id: UUID) -> MailOutbound:
    async with app.state.sessions() as session:
        row = await session.get(MailOutbound, row_id)
    assert row is not None
    return row


async def _notices_to(app: FastAPI, address: str) -> list[MailOutbound]:
    """The notices the queue wrote for a sender: no sender of their own, and the address as the
    recipient."""
    async with app.state.sessions() as session:
        found = await session.scalars(
            select(MailOutbound).where(MailOutbound.recipient == address, MailOutbound.sender == "")
        )
        return list(found)


def _job(row_id: UUID, attempts: int = 0, created_at: datetime = NOW) -> queue.Job:
    """The job that a worker would take for this row, as the row was enqueued."""
    return queue.Job(
        id=row_id,
        account_id=None,
        sender="",
        recipient="x@outside.example",
        raw=RAW,
        notify=None,
        ret=None,
        envid=None,
        orcpt=None,
        attempts=attempts,
        created_at=created_at,
    )


async def test_mail_for_a_mailbox_here_is_stored_in_it_and_its_row_is_sent(app: FastAPI) -> None:
    domain, ids = await _domain(app)
    row_ids = await _enqueue(app, ids["ann"], f"ann@{domain}", [queue.Recipient(f"bob@{domain}")])
    assert await _worker(app).run_once() == 1
    row = await _row(app, row_ids[0])
    assert row.status == "sent"
    assert row.used_tls is False
    async with app.state.sessions() as session:
        folder = await storage.folder(session, ids["bob"], "INBOX")
        assert (await storage.counts(session, folder))["messages"] == 1


async def test_a_row_is_not_sent_before_it_is_due(app: FastAPI) -> None:
    domain, ids = await _domain(app)
    await _enqueue(app, ids["ann"], f"ann@{domain}", [queue.Recipient(f"bob@{domain}")])
    early = _worker(app, clock=NOW - timedelta(minutes=1))
    assert await early.run_once() == 0


async def test_a_full_mailbox_defers_the_row_for_a_retry_in_five_minutes(app: FastAPI) -> None:
    domain, ids = await _domain(app, quota=10)
    row_ids = await _enqueue(app, ids["ann"], f"ann@{domain}", [queue.Recipient(f"bob@{domain}")])
    assert await _worker(app).run_once() == 1
    row = await _row(app, row_ids[0])
    assert row.status == "queued"
    assert row.attempts == 1
    assert row.last_error == "the mailbox is full"
    assert row.next_attempt_at == NOW + timedelta(minutes=5)


async def test_a_mail_to_a_missing_mailbox_here_fails_and_tells_the_sender(app: FastAPI) -> None:
    domain, ids = await _domain(app)
    sender = f"ann@{domain}"
    row_ids = await _enqueue(app, ids["ann"], sender, [queue.Recipient(f"nobody@{domain}")])
    await _worker(app).run_once()
    row = await _row(app, row_ids[0])
    assert row.status == "failed"
    assert row.last_error == "no such user here"
    notices = await _notices_to(app, sender)
    assert len(notices) == 1
    assert b"failed" in notices[0].raw


async def test_no_notice_is_sent_when_the_sender_asks_never(app: FastAPI) -> None:
    domain, ids = await _domain(app)
    sender = f"ann@{domain}"
    await _enqueue(app, ids["ann"], sender, [queue.Recipient(f"nobody@{domain}", "NEVER")])
    await _worker(app).run_once()
    assert await _notices_to(app, sender) == []


async def test_a_remote_delivery_is_recorded_with_its_tls_use_and_a_success_notice(
    app: FastAPI, monkeypatch: pytest.MonkeyPatch
) -> None:
    domain, ids = await _domain(app)
    sender = f"ann@{domain}"
    calls: list[tuple[str, str]] = []

    async def deliver(
        sender_text: str,
        recipient: str,
        raw: bytes,
        settings: MailserverSettings,
        lookup: Lookup,
        sts: Sts,
    ) -> Outcome:
        calls.append((sender_text, recipient))
        return Delivered(tls=True, host="mx.outside.example")

    monkeypatch.setattr(queue, "deliver", deliver)
    row_ids = await _enqueue(
        app, ids["ann"], sender, [queue.Recipient("x@outside.example", "SUCCESS")]
    )
    await _worker(app).run_once()
    row = await _row(app, row_ids[0])
    assert row.status == "sent"
    assert row.used_tls is True
    assert row.finished_at == NOW
    assert calls == [(sender, "x@outside.example")]
    notices = await _notices_to(app, sender)
    assert len(notices) == 1
    assert b"delivered" in notices[0].raw


async def test_an_alias_that_forwards_outside_is_delivered_to_its_target(
    app: FastAPI, monkeypatch: pytest.MonkeyPatch
) -> None:
    domain, ids = await _domain(app)
    async with app.state.sessions() as session:
        await accounts.create_alias(session, f"out@{domain}", "someone@elsewhere.net")
        await session.commit()
    calls: list[str] = []

    async def deliver(
        sender: str,
        recipient: str,
        raw: bytes,
        settings: MailserverSettings,
        lookup: Lookup,
        sts: Sts,
    ) -> Outcome:
        calls.append(recipient)
        return Delivered(tls=False, host="elsewhere.net")

    monkeypatch.setattr(queue, "deliver", deliver)
    row_ids = await _enqueue(app, ids["ann"], f"ann@{domain}", [queue.Recipient(f"out@{domain}")])
    await _worker(app).run_once()
    assert calls == ["someone@elsewhere.net"]
    assert (await _row(app, row_ids[0])).status == "sent"


async def test_a_temporary_remote_failure_is_retried_and_a_delay_notice_is_sent(
    app: FastAPI, monkeypatch: pytest.MonkeyPatch
) -> None:
    domain, ids = await _domain(app)
    sender = f"ann@{domain}"

    async def deliver(
        sender: str,
        recipient: str,
        raw: bytes,
        settings: MailserverSettings,
        lookup: Lookup,
        sts: Sts,
    ) -> Outcome:
        return Deferred("451 try later")

    monkeypatch.setattr(queue, "deliver", deliver)
    row_ids = await _enqueue(
        app, ids["ann"], sender, [queue.Recipient("x@outside.example", "DELAY")]
    )
    await _worker(app).run_once()
    row = await _row(app, row_ids[0])
    assert row.status == "queued"
    assert row.attempts == 1
    assert row.last_error == "451 try later"
    assert row.next_attempt_at == NOW + timedelta(minutes=5)
    notices = await _notices_to(app, sender)
    assert len(notices) == 1
    assert b"delayed" in notices[0].raw


async def test_each_failed_attempt_waits_longer_than_the_one_before(app: FastAPI) -> None:
    domain, ids = await _domain(app)
    row_ids = await _enqueue(
        app, ids["ann"], f"ann@{domain}", [queue.Recipient("x@outside.example")]
    )
    async with app.state.sessions() as session:
        await queue.record(
            session, _job(row_ids[0], attempts=2), Deferred("421 busy"), _settings(), NOW
        )
        await session.commit()
    row = await _row(app, row_ids[0])
    assert row.attempts == 3
    assert row.next_attempt_at == NOW + timedelta(minutes=30)


async def test_a_deferral_after_the_give_up_time_fails_the_row(app: FastAPI) -> None:
    domain, ids = await _domain(app)
    row_ids = await _enqueue(
        app, ids["ann"], f"ann@{domain}", [queue.Recipient("x@outside.example")]
    )
    settings = _settings()
    old = NOW - timedelta(days=settings.give_up_days)
    async with app.state.sessions() as session:
        await queue.record(
            session, _job(row_ids[0], created_at=old), Deferred("421 busy"), settings, NOW
        )
        await session.commit()
    row = await _row(app, row_ids[0])
    assert row.status == "failed"
    assert row.last_error == "421 busy"


async def test_a_result_for_a_row_that_is_gone_sends_no_notice(app: FastAPI) -> None:
    domain, _ = await _domain(app)
    sender = f"ann@{domain}"
    async with app.state.sessions() as session:
        await queue.record(session, _job(uuid.uuid4()), Failed("550 no"), _settings(), NOW)
        await session.commit()
    assert await _notices_to(app, sender) == []


async def test_run_sends_batches_until_the_stop_event_is_set(
    app: FastAPI, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(queue, "IDLE_SECONDS", 0.01)
    worker = _worker(app)
    stop = asyncio.Event()
    calls: list[int] = []

    async def run_once() -> int:
        calls.append(len(calls))
        if len(calls) > 1:
            stop.set()
        return 0

    monkeypatch.setattr(worker, "run_once", run_once)
    await asyncio.wait_for(worker.run(stop), timeout=5)
    assert len(calls) == 2


async def test_run_goes_on_at_once_while_a_batch_has_work(
    app: FastAPI, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(queue, "IDLE_SECONDS", 0.01)
    worker = _worker(app)
    stop = asyncio.Event()
    calls: list[int] = []

    async def run_once() -> int:
        calls.append(len(calls))
        if len(calls) == 1:
            return 3
        stop.set()
        return 0

    monkeypatch.setattr(worker, "run_once", run_once)
    await asyncio.wait_for(worker.run(stop), timeout=5)
    assert len(calls) == 2
