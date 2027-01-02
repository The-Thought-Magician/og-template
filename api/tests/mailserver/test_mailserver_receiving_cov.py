"""Mail from other servers on port 25, through the door of receiving: the answer to each RCPT TO,
the checks on a whole message and what each one decides, the Sieve plan of each recipient, the
forwards and their ARC seal, and the storage. Each test uses its own domains, against the test
database; the DNS is empty, so the checks find no record to judge by."""

import secrets
import uuid
from datetime import UTC, datetime

import pytest
from fastapi import FastAPI
from pydantic import SecretStr
from sqlalchemy import select

from app.mailserver import accounts, domains, receiving, sieve_store, spam, storage
from app.mailserver.settings_mail import MailserverSettings
from app.mailserver.tables_mail import MailOutbound
from tests.mailserver.fakes import FakeLookup

NOW = datetime(2027, 1, 1, 12, 0, tzinfo=UTC)
PASSWORD = "correct horse battery"


def _settings(**changes: object) -> MailserverSettings:
    base = MailserverSettings.model_validate({"hostname": "mail.example.com", "greylisting": False})
    return base.model_copy(update=changes)


def _names() -> tuple[str, str]:
    """A domain for the recipients and a sender domain, both new to the database."""
    token = secrets.token_hex(4)
    return f"{token}.example", f"{token}.sender.example"


def _message(domain: str, sender_domain: str, extra: str = "") -> bytes:
    return (
        f"From: Bob <bob@{sender_domain}>\r\n"
        f"To: ann@{domain}\r\n"
        "Subject: hello\r\n"
        f"Message-ID: <1@{sender_domain}>\r\n"
        f"{extra}"
        "\r\nhello there\r\n"
    ).encode()


async def _domain(app: FastAPI, domain: str) -> None:
    async with app.state.sessions() as session:
        await accounts.add_domain(session, domain)
        await session.commit()


async def _account(
    app: FastAPI, domain: str, settings: MailserverSettings, local: str = "ann"
) -> uuid.UUID:
    async with app.state.sessions() as session:
        account = await accounts.create_account(session, f"{local}@{domain}", PASSWORD, settings)
        await session.commit()
        return account.id


async def _accept(
    app: FastAPI,
    settings: MailserverSettings,
    sender: str,
    helo: str,
    recipients: tuple[str, ...],
    raw: bytes,
) -> receiving.Reply:
    envelope = receiving.Envelope(ip="192.0.2.10", helo=helo, sender=sender, recipients=recipients)
    async with app.state.sessions() as session:
        reply = await receiving.accept_data(session, settings, FakeLookup(), envelope, raw, NOW)
        await session.commit()
    return reply


async def _count(app: FastAPI, account_id: uuid.UUID, name: str) -> int:
    async with app.state.sessions() as session:
        folder = await storage.folder(session, account_id, name)
        return (await storage.counts(session, folder))["messages"]


async def test_a_recipient_that_is_not_an_address_gets_501(app: FastAPI) -> None:
    async with app.state.sessions() as session:
        reply = await receiving.check_recipient(
            session, _settings(), "192.0.2.10", "bob@sender.example", "not-an-address", NOW
        )
    assert reply == receiving.Reply(501, "5.1.3 the address is not valid")


async def test_a_recipient_of_another_domain_is_refused_as_a_relay(app: FastAPI) -> None:
    async with app.state.sessions() as session:
        reply = await receiving.check_recipient(
            session, _settings(), "192.0.2.10", "bob@sender.example", "ann@elsewhere.example", NOW
        )
    assert reply is not None and reply.code == 554


async def test_a_recipient_with_no_account_here_gets_550(app: FastAPI) -> None:
    domain, _ = _names()
    await _domain(app, domain)
    async with app.state.sessions() as session:
        reply = await receiving.check_recipient(
            session, _settings(), "192.0.2.10", "bob@sender.example", f"nobody@{domain}", NOW
        )
    assert reply == receiving.Reply(550, "5.1.1 no such user here")


async def test_a_new_triplet_is_greylisted_and_a_known_recipient_is_accepted_without_it(
    app: FastAPI,
) -> None:
    domain, _ = _names()
    await _domain(app, domain)
    await _account(app, domain, _settings())
    recipient = f"ann@{domain}"
    async with app.state.sessions() as session:
        greylisted = await receiving.check_recipient(
            session, _settings(greylisting=True), "192.0.2.10", "bob@sender.example", recipient, NOW
        )
        await session.rollback()
    assert greylisted == receiving.Reply(450, "4.7.1 greylisted, try again in a few minutes")
    async with app.state.sessions() as session:
        accepted = await receiving.check_recipient(
            session, _settings(), "192.0.2.10", "bob@sender.example", recipient, NOW
        )
    assert accepted is None


async def test_a_message_through_more_than_fifty_servers_is_refused(app: FastAPI) -> None:
    domain, sender_domain = _names()
    await _domain(app, domain)
    await _account(app, domain, _settings())
    trace = "".join(f"Received: from hop{number}.example\r\n" for number in range(51))
    reply = await _accept(
        app,
        _settings(),
        f"bob@{sender_domain}",
        f"mx.{sender_domain}",
        (f"ann@{domain}",),
        _message(domain, sender_domain, trace),
    )
    assert reply == receiving.Reply(554, "5.4.6 the message has passed through too many servers")


async def test_a_blocked_sender_is_refused_with_the_reason_of_the_block(app: FastAPI) -> None:
    domain, sender_domain = _names()
    await _domain(app, domain)
    await _account(app, domain, _settings())
    sender = f"bob@{sender_domain}"
    async with app.state.sessions() as session:
        await spam.add_block(session, "address", sender, "test reason")
        await session.commit()
    reply = await _accept(
        app,
        _settings(),
        sender,
        f"mx.{sender_domain}",
        (f"ann@{domain}",),
        _message(domain, sender_domain),
    )
    assert reply == receiving.Reply(550, "5.7.1 refused: test reason")


async def test_a_message_the_score_rejects_is_refused_as_spam(app: FastAPI) -> None:
    domain, sender_domain = _names()
    await _domain(app, domain)
    await _account(app, domain, _settings())
    reply = await _accept(
        app,
        _settings(reject_score=1.0),
        f"bob@{sender_domain}",
        "localhost",
        (f"ann@{domain}",),
        _message(domain, sender_domain),
    )
    assert reply.code == 550
    assert reply.text.startswith("5.7.1 refused as spam: ")
    assert "HELO name is not a domain name" in reply.text


async def test_a_message_the_score_marks_as_junk_is_kept_in_the_junk_folder(app: FastAPI) -> None:
    domain, sender_domain = _names()
    await _domain(app, domain)
    account = await _account(app, domain, _settings())
    reply = await _accept(
        app,
        _settings(junk_score=1.0, reject_score=10.0),
        f"bob@{sender_domain}",
        "localhost",
        (f"ann@{domain}",),
        _message(domain, sender_domain),
    )
    assert reply == receiving.Reply(250, "2.0.0 accepted")
    assert await _count(app, account, "Junk") == 1
    assert await _count(app, account, "INBOX") == 0


async def test_a_clean_message_is_stored_once_even_when_listed_twice(app: FastAPI) -> None:
    domain, sender_domain = _names()
    await _domain(app, domain)
    account = await _account(app, domain, _settings())
    address = f"ann@{domain}"
    reply = await _accept(
        app,
        _settings(),
        f"bob@{sender_domain}",
        f"mx.{sender_domain}",
        (address, address),
        _message(domain, sender_domain),
    )
    assert reply == receiving.Reply(250, "2.0.0 accepted")
    assert await _count(app, account, "INBOX") == 1


async def test_a_message_to_no_local_user_is_refused(app: FastAPI) -> None:
    domain, sender_domain = _names()
    await _domain(app, domain)
    await _account(app, domain, _settings())
    reply = await _accept(
        app,
        _settings(),
        f"bob@{sender_domain}",
        f"mx.{sender_domain}",
        (f"nobody@{domain}",),
        _message(domain, sender_domain),
    )
    assert reply == receiving.Reply(550, "5.1.1 no such user here")


async def test_a_forward_is_queued_to_its_outside_address_without_a_seal_when_no_key(
    app: FastAPI,
) -> None:
    domain, sender_domain = _names()
    await _domain(app, domain)
    await _account(app, domain, _settings())
    async with app.state.sessions() as session:
        await accounts.create_alias(session, f"out@{domain}", "someone@elsewhere.example")
        await session.commit()
    reply = await _accept(
        app,
        _settings(),
        f"bob@{sender_domain}",
        f"mx.{sender_domain}",
        (f"out@{domain}",),
        _message(domain, sender_domain),
    )
    assert reply == receiving.Reply(250, "2.0.0 accepted")
    async with app.state.sessions() as session:
        rows = list(
            await session.scalars(
                select(MailOutbound).where(MailOutbound.recipient == "someone@elsewhere.example")
            )
        )
    assert len(rows) == 1
    assert b"ARC-Seal" not in rows[0].raw


async def test_a_forward_is_arc_sealed_with_the_key_of_its_domain(app: FastAPI) -> None:
    domain, sender_domain = _names()
    await _domain(app, domain)
    await _account(app, domain, _settings())
    secret = "9jKcu7Prm2eJbT1nz8kUE8rRb8tbR3-6Q9nv1vW8_3g="
    async with app.state.sessions() as session:
        await accounts.create_alias(session, f"out@{domain}", "someone@elsewhere.example")
        row = await accounts.domain_row(session, domain)
        assert row is not None
        await domains.ensure_key(session, row, secret)
        await session.commit()
    reply = await _accept(
        app,
        _settings(key_secret=SecretStr(secret)),
        f"bob@{sender_domain}",
        f"mx.{sender_domain}",
        (f"out@{domain}",),
        _message(domain, sender_domain),
    )
    assert reply == receiving.Reply(250, "2.0.0 accepted")
    async with app.state.sessions() as session:
        rows = list(
            await session.scalars(
                select(MailOutbound).where(MailOutbound.recipient == "someone@elsewhere.example")
            )
        )
    assert len(rows) == 1
    assert b"ARC-Seal" in rows[0].raw


async def test_a_forward_whose_domain_key_cannot_be_opened_goes_on_unsealed(app: FastAPI) -> None:
    domain, sender_domain = _names()
    await _domain(app, domain)
    await _account(app, domain, _settings())
    secret = "9jKcu7Prm2eJbT1nz8kUE8rRb8tbR3-6Q9nv1vW8_3g="
    async with app.state.sessions() as session:
        await accounts.create_alias(session, f"out@{domain}", "someone@elsewhere.example")
        row = await accounts.domain_row(session, domain)
        assert row is not None
        await domains.ensure_key(session, row, secret)
        await session.commit()
    # The domain has a key, but the server has no secret to open it: the message is not sealed.
    reply = await _accept(
        app,
        _settings(),
        f"bob@{sender_domain}",
        f"mx.{sender_domain}",
        (f"out@{domain}",),
        _message(domain, sender_domain),
    )
    assert reply == receiving.Reply(250, "2.0.0 accepted")
    async with app.state.sessions() as session:
        rows = list(
            await session.scalars(
                select(MailOutbound).where(MailOutbound.recipient == "someone@elsewhere.example")
            )
        )
    assert len(rows) == 1
    assert b"ARC-Seal" not in rows[0].raw


async def test_a_sieve_redirect_queues_the_copy_and_keeps_no_local_one(app: FastAPI) -> None:
    domain, sender_domain = _names()
    await _domain(app, domain)
    account = await _account(app, domain, _settings())
    # redirect is a core action of Sieve: it needs no require line.
    script = 'redirect "copy@elsewhere.example";\n'
    async with app.state.sessions() as session:
        await sieve_store.put_script(session, account, "main", script, 100000)
        await sieve_store.set_active(session, account, "main")
        await session.commit()
    reply = await _accept(
        app,
        _settings(),
        f"bob@{sender_domain}",
        f"mx.{sender_domain}",
        (f"ann@{domain}",),
        _message(domain, sender_domain),
    )
    assert reply == receiving.Reply(250, "2.0.0 accepted")
    assert await _count(app, account, "INBOX") == 0
    async with app.state.sessions() as session:
        rows = list(
            await session.scalars(
                select(MailOutbound).where(MailOutbound.recipient == "copy@elsewhere.example")
            )
        )
    assert len(rows) == 1


async def test_a_sieve_fileinto_an_existing_folder_stores_there(app: FastAPI) -> None:
    domain, sender_domain = _names()
    await _domain(app, domain)
    account = await _account(app, domain, _settings())
    async with app.state.sessions() as session:
        await storage.create_folder(session, account, "Lists")
        await sieve_store.put_script(
            session, account, "main", 'require ["fileinto"];\nfileinto "Lists";\n', 100000
        )
        await sieve_store.set_active(session, account, "main")
        await session.commit()
    reply = await _accept(
        app,
        _settings(),
        f"bob@{sender_domain}",
        f"mx.{sender_domain}",
        (f"ann@{domain}",),
        _message(domain, sender_domain),
    )
    assert reply == receiving.Reply(250, "2.0.0 accepted")
    assert await _count(app, account, "Lists") == 1
    assert await _count(app, account, "INBOX") == 0


async def test_a_sieve_fileinto_a_missing_folder_falls_back_to_inbox(app: FastAPI) -> None:
    domain, sender_domain = _names()
    await _domain(app, domain)
    account = await _account(app, domain, _settings())
    async with app.state.sessions() as session:
        await sieve_store.put_script(
            session, account, "main", 'require ["fileinto"];\nfileinto "Missing";\n', 100000
        )
        await sieve_store.set_active(session, account, "main")
        await session.commit()
    reply = await _accept(
        app,
        _settings(),
        f"bob@{sender_domain}",
        f"mx.{sender_domain}",
        (f"ann@{domain}",),
        _message(domain, sender_domain),
    )
    assert reply == receiving.Reply(250, "2.0.0 accepted")
    assert await _count(app, account, "INBOX") == 1


async def test_a_sieve_inbox_copy_of_a_junk_message_stays_in_junk(app: FastAPI) -> None:
    domain, sender_domain = _names()
    await _domain(app, domain)
    account = await _account(app, domain, _settings())
    async with app.state.sessions() as session:
        await sieve_store.put_script(
            session, account, "main", 'require ["fileinto"];\nfileinto "INBOX";\n', 100000
        )
        await sieve_store.set_active(session, account, "main")
        await session.commit()
    reply = await _accept(
        app,
        _settings(junk_score=1.0, reject_score=10.0),
        f"bob@{sender_domain}",
        "localhost",
        (f"ann@{domain}",),
        _message(domain, sender_domain),
    )
    assert reply == receiving.Reply(250, "2.0.0 accepted")
    assert await _count(app, account, "Junk") == 1
    assert await _count(app, account, "INBOX") == 0


async def test_a_sieve_reject_refuses_the_whole_message_and_stores_nothing(app: FastAPI) -> None:
    domain, sender_domain = _names()
    await _domain(app, domain)
    account = await _account(app, domain, _settings())
    async with app.state.sessions() as session:
        await sieve_store.put_script(
            session, account, "main", 'require ["reject"];\nreject "no thanks";\n', 100000
        )
        await sieve_store.set_active(session, account, "main")
        await session.commit()
    reply = await _accept(
        app,
        _settings(),
        f"bob@{sender_domain}",
        f"mx.{sender_domain}",
        (f"ann@{domain}",),
        _message(domain, sender_domain),
    )
    assert reply.code == 550
    assert await _count(app, account, "INBOX") == 0


async def test_a_full_mailbox_gives_a_temporary_error_and_stores_nothing(app: FastAPI) -> None:
    domain, sender_domain = _names()
    await _domain(app, domain)
    account = await _account(app, domain, _settings(account_quota_bytes=100))
    reply = await _accept(
        app,
        _settings(account_quota_bytes=100),
        f"bob@{sender_domain}",
        f"mx.{sender_domain}",
        (f"ann@{domain}",),
        _message(domain, sender_domain, "X-Padding: " + "x" * 200 + "\r\n"),
    )
    assert reply.code == 452
    assert reply.text.startswith("4.2.2 ")
    assert await _count(app, account, "INBOX") == 0


def test_the_cv_of_a_seal_is_none_pass_or_fail() -> None:
    assert receiving._chain("none") == "none"
    assert receiving._chain("pass") == "pass"
    assert receiving._chain("fail") == "fail"
    assert receiving._chain("temperror") == "fail"


async def test_a_script_that_fails_while_running_keeps_the_mail_where_the_checks_put_it(
    app: FastAPI, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    domain, sender_domain = _names()
    await _domain(app, domain)
    account = await _account(app, domain, _settings())
    async with app.state.sessions() as session:
        await sieve_store.put_script(
            session, account, "main", 'require ["fileinto"];\nfileinto "Lists";\n', 100000
        )
        await sieve_store.set_active(session, account, "main")
        await session.commit()

    def failing(script: str, raw: bytes, envelope: object) -> None:
        raise ValueError("a detail of the run")

    monkeypatch.setattr("app.mailserver.sieve_run.evaluate", failing)
    reply = await _accept(
        app,
        _settings(),
        f"bob@{sender_domain}",
        f"mx.{sender_domain}",
        (f"ann@{domain}",),
        _message(domain, sender_domain),
    )
    assert reply == receiving.Reply(250, "2.0.0 accepted")
    assert await _count(app, account, "INBOX") == 1
    assert "sieve script skipped: ValueError" in caplog.text
    assert "a detail of the run" not in caplog.text
