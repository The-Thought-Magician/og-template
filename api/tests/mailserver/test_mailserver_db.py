"""Storage, sign-in and the queue against the test database, as the other database tests do.

Each test uses its own domain, so the tests do not depend on each other.
"""

import secrets
from datetime import UTC, datetime
from uuid import UUID

import pytest
from fastapi import FastAPI
from sqlalchemy import select

from app.mailserver import accounts, queue, storage
from app.mailserver.delivery import Failed
from app.mailserver.settings_mail import MailserverSettings
from app.mailserver.tables_mail import MailOutbound

NOW = datetime(2027, 1, 1, tzinfo=UTC)
PASSWORD = "correct horse battery"


def _settings(account_quota_bytes: int = 1_000_000_000) -> MailserverSettings:
    return MailserverSettings(
        _env_file=None,  # pyright: ignore[reportCallIssue]
        hostname="mail.example.com",
        max_failed_logins=2,
        account_quota_bytes=account_quota_bytes,
    )


async def _mailbox(app: FastAPI, settings: MailserverSettings) -> tuple[UUID, str]:
    domain = f"{secrets.token_hex(4)}.example"
    async with app.state.sessions() as session:
        await accounts.add_domain(session, domain)
        account = await accounts.create_account(session, f"ann@{domain}", PASSWORD, settings)
        await session.commit()
        return account.id, domain


async def test_uids_and_counts(app: FastAPI) -> None:
    account_id, _ = await _mailbox(app, _settings())
    async with app.state.sessions() as session:
        first = await storage.append(session, account_id, "INBOX", b"A: 1\r\n\r\none\r\n", (), NOW)
        second = await storage.append(
            session, account_id, "inbox", b"A: 2\r\n\r\ntwo\r\n", ("\\Seen",), NOW
        )
        assert (first.uid, second.uid) == (1, 2)
        assert second.modseq > first.modseq
        folder = await storage.folder(session, account_id, "INBOX")
        numbers = await storage.counts(session, folder)
        assert (numbers["messages"], numbers["unseen"], numbers["uidnext"]) == (2, 1, 3)
        await session.commit()


async def test_full_mailbox_is_refused(app: FastAPI) -> None:
    account_id, _ = await _mailbox(app, _settings(account_quota_bytes=100))
    async with app.state.sessions() as session:
        await storage.append(session, account_id, "INBOX", b"x" * 60, (), NOW)
        with pytest.raises(storage.StorageError, match="full"):
            await storage.append(session, account_id, "INBOX", b"y" * 60, (), NOW)
        await session.rollback()


async def test_lockout_after_wrong_passwords(app: FastAPI) -> None:
    settings = _settings()
    _, domain = await _mailbox(app, settings)
    address = f"ann@{domain}"
    for _ in range(2):
        async with app.state.sessions() as session:
            assert (
                await accounts.authenticate(session, address, "wrong password here", NOW, settings)
                is None
            )
            await session.commit()
    async with app.state.sessions() as session:
        assert await accounts.authenticate(session, address, PASSWORD, NOW, settings) is None
        await session.commit()


async def test_alias_resolves_to_local_or_outside(app: FastAPI) -> None:
    settings = _settings()
    account_id, domain = await _mailbox(app, settings)
    async with app.state.sessions() as session:
        await accounts.create_alias(session, f"sales@{domain}", f"ann@{domain}")
        await accounts.create_alias(session, f"out@{domain}", "someone@elsewhere.net")
        await session.commit()
    async with app.state.sessions() as session:
        local = await accounts.resolve(session, f"sales@{domain}")
        outside = await accounts.resolve(session, f"out@{domain}")
        assert isinstance(local, accounts.Local) and local.account.id == account_id
        assert isinstance(outside, accounts.Forward) and outside.target == "someone@elsewhere.net"
        assert await accounts.resolve(session, f"nobody@{domain}") is None


async def test_failed_send_queues_a_notice_to_the_sender(app: FastAPI) -> None:
    settings = _settings()
    account_id, domain = await _mailbox(app, settings)
    sender = f"ann@{domain}"
    async with app.state.sessions() as session:
        rows = await queue.enqueue(
            session,
            account_id=account_id,
            sender=sender,
            recipients=[queue.Recipient("bob@elsewhere.net", "FAILURE")],
            raw=b"From: ann\r\n\r\nhi\r\n",
            ret=None,
            envid=None,
            now=NOW,
        )
        await session.commit()
        job_id = rows[0].id
    async with app.state.sessions() as session:
        jobs = await queue.lease(session, NOW, limit=100000)
        await session.commit()
    job = next(item for item in jobs if item.id == job_id)
    async with app.state.sessions() as session:
        await queue.record(session, job, Failed("550 no such user"), settings, NOW)
        await session.commit()
    async with app.state.sessions() as session:
        row = await session.get(MailOutbound, job_id)
        notices = list(
            await session.scalars(select(MailOutbound).where(MailOutbound.recipient == sender))
        )
        assert row is not None and row.status == "failed"
        assert any(notice.sender == "" and b"failed" in notice.raw for notice in notices)
