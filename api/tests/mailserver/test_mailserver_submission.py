"""Mail that a signed-in client sends, against the test database: who may send as whom, the limits,
the headers that are added, the DKIM signature, and where each recipient's copy goes.
"""

import secrets
from datetime import UTC, datetime
from uuid import UUID

from cryptography.fernet import Fernet
from fastapi import FastAPI
from pydantic import SecretStr
from sqlalchemy import select

from app.mailserver import accounts, domains, message, queue, submission
from app.mailserver.settings_mail import MailserverSettings
from app.mailserver.tables_mail import MailAccount, MailItem, MailOutbound

NOW = datetime(2027, 1, 1, tzinfo=UTC)
PASSWORD = "correct horse battery"


def _settings(
    quota: int = 1_000_000, sends_per_hour: int = 200, key_secret: SecretStr | None = None
) -> MailserverSettings:
    return MailserverSettings.model_validate(
        {
            "hostname": "mail.example.com",
            "account_quota_bytes": quota,
            "sends_per_hour": sends_per_hour,
            "key_secret": key_secret,
        }
    )


async def _domain(app: FastAPI, settings: MailserverSettings) -> tuple[str, dict[str, UUID]]:
    """A new domain with two mailboxes, ann and bob. Each test has its own domain."""
    domain = f"{secrets.token_hex(4)}.example"
    ids: dict[str, UUID] = {}
    async with app.state.sessions() as session:
        await accounts.add_domain(session, domain)
        for local in ("ann", "bob"):
            account = await accounts.create_account(
                session, f"{local}@{domain}", PASSWORD, settings
            )
            ids[local] = account.id
        await session.commit()
    return domain, ids


def _request(
    sender: str, *recipients: str, client_name: str = "client.example"
) -> submission.Request:
    return submission.Request(
        sender=sender,
        recipients=tuple(queue.Recipient(address) for address in recipients),
        ret=None,
        envid=None,
        client_name=client_name,
    )


def _mail(domain: str, subject: str = "hi", extra: bytes = b"") -> bytes:
    return (
        f"From: ann@{domain}\r\nTo: bob@{domain}\r\nSubject: {subject}\r\n".encode()
        + extra
        + b"\r\nhello\r\n"
    )


async def _accept(
    app: FastAPI,
    settings: MailserverSettings,
    sender_id: UUID,
    request: submission.Request,
    raw: bytes,
) -> submission.Reply:
    async with app.state.sessions() as session:
        account = await session.get(MailAccount, sender_id)
        assert account is not None
        reply = await submission.accept(session, settings, account, request, raw, NOW)
        await session.commit()
        return reply


async def _stored(app: FastAPI, account_id: UUID) -> list[bytes]:
    async with app.state.sessions() as session:
        return list(
            await session.scalars(select(MailItem.raw).where(MailItem.account_id == account_id))
        )


async def _queued_for(app: FastAPI, sender_id: UUID) -> list[str]:
    async with app.state.sessions() as session:
        rows = await session.scalars(
            select(MailOutbound.recipient).where(MailOutbound.account_id == sender_id)
        )
        return list(rows)


async def test_a_client_may_send_only_as_its_own_address(app: FastAPI) -> None:
    settings = _settings()
    domain, ids = await _domain(app, settings)
    async with app.state.sessions() as session:
        account = await session.get(MailAccount, ids["ann"])
        assert account is not None
        own = await submission.check_sender(session, account, f"ann@{domain}")
        other = await submission.check_sender(session, account, "someone@elsewhere.example")
        empty = await submission.check_sender(session, account, "")
    assert own is None
    assert other == submission.Reply(553, "5.7.1 you may not send mail as that address")
    assert empty == submission.Reply(553, "5.7.1 you may not send mail as that address")


async def test_a_client_may_send_as_an_alias_that_points_to_its_address(app: FastAPI) -> None:
    settings = _settings()
    domain, ids = await _domain(app, settings)
    async with app.state.sessions() as session:
        await accounts.create_alias(session, f"sales@{domain}", f"ann@{domain}")
        account = await session.get(MailAccount, ids["ann"])
        assert account is not None
        assert await submission.check_sender(session, account, f"sales@{domain}") is None
        await session.commit()


async def test_recipients_are_limited_and_must_be_addresses() -> None:
    assert await submission.check_recipient("ok@example.com", 0) is None
    too_many = await submission.check_recipient("ok@example.com", submission.MAX_RECIPIENTS)
    assert too_many == submission.Reply(452, "4.5.3 too many recipients in this message")
    bad = await submission.check_recipient("not an address", 0)
    assert bad == submission.Reply(501, "5.1.3 the address is not valid")


async def test_sends_beyond_the_hourly_limit_are_refused_until_the_hour_turns(app: FastAPI) -> None:
    settings = _settings(sends_per_hour=2)
    _, ids = await _domain(app, settings)
    async with app.state.sessions() as session:
        account = await session.get(MailAccount, ids["ann"])
        assert account is not None
        first = await submission.sending_allowed(session, settings, account, NOW)
        second = await submission.sending_allowed(session, settings, account, NOW)
        third = await submission.sending_allowed(session, settings, account, NOW)
        await session.commit()
    assert first is None and second is None
    assert third == submission.Reply(
        451, "4.7.1 the sending limit for this hour is reached, try again later"
    )


async def test_a_message_that_passed_through_too_many_servers_is_refused(app: FastAPI) -> None:
    settings = _settings()
    domain, ids = await _domain(app, settings)
    loops = b"Received: from a by b\r\n" * (submission.MAX_RECEIVED + 1)
    reply = await _accept(
        app,
        settings,
        ids["ann"],
        _request(f"ann@{domain}", f"bob@{domain}"),
        _mail(domain, extra=loops),
    )
    assert reply == submission.Reply(554, "5.4.6 the message has passed through too many servers")


async def test_the_from_address_must_use_the_domain_of_the_sending_address(app: FastAPI) -> None:
    settings = _settings()
    domain, ids = await _domain(app, settings)
    forged = b"From: ceo@big.example\r\nTo: bob@x.example\r\n\r\nhi\r\n"
    reply = await _accept(
        app, settings, ids["ann"], _request(f"ann@{domain}", f"bob@{domain}"), forged
    )
    assert reply == submission.Reply(
        553, "5.7.1 the From address must use the domain of the sending address"
    )


async def test_a_local_recipient_gets_the_mail_and_the_sender_keeps_a_copy(app: FastAPI) -> None:
    settings = _settings()
    domain, ids = await _domain(app, settings)
    raw = _mail(domain)
    reply = await _accept(
        app,
        settings,
        ids["ann"],
        _request(f"ann@{domain}", f"bob@{domain}", client_name="client.example"),
        raw,
    )
    assert reply == submission.Reply(250, "2.0.0 accepted and queued")
    [delivered] = await _stored(app, ids["bob"])
    assert delivered.startswith(b"Received: from client.example by mail.example.com with ESMTPSA; ")
    assert len(await _stored(app, ids["ann"])) == 1
    [message_id] = message.values(delivered, "Message-ID")
    assert message_id.startswith("<") and message_id.endswith(f"@{domain}>")
    assert len(message.values(delivered, "Date")) == 1


async def test_the_date_and_message_id_a_client_sent_are_kept(app: FastAPI) -> None:
    settings = _settings()
    domain, ids = await _domain(app, settings)
    extra = b"Date: Tue, 01 Jan 2027 00:00:00 +0000\r\nMessage-ID: <mine@client.example>\r\n"
    await _accept(
        app,
        settings,
        ids["ann"],
        _request(f"ann@{domain}", f"bob@{domain}"),
        _mail(domain, extra=extra),
    )
    [delivered] = await _stored(app, ids["bob"])
    assert message.values(delivered, "Message-ID") == ["<mine@client.example>"]
    assert message.values(delivered, "Date") == ["Tue, 01 Jan 2027 00:00:00 +0000"]


async def test_the_client_name_cannot_add_a_header_line(app: FastAPI) -> None:
    settings = _settings()
    domain, ids = await _domain(app, settings)
    bad_name = "bad(name);\r\nBcc: x@elsewhere.example"
    await _accept(
        app,
        settings,
        ids["ann"],
        _request(f"ann@{domain}", f"bob@{domain}", client_name=bad_name),
        _mail(domain),
    )
    [delivered] = await _stored(app, ids["bob"])
    assert delivered.startswith(
        b"Received: from badnameBcc: x@elsewhere.example by mail.example.com"
    )
    assert not any(line.startswith(b"Bcc:") for line in delivered.split(b"\r\n"))


async def test_a_remote_recipient_is_queued_once_per_address_however_it_is_written(
    app: FastAPI,
) -> None:
    settings = _settings()
    domain, ids = await _domain(app, settings)
    request = _request(
        f"ann@{domain}",
        "x@outside.example",
        "X@outside.example",
        f"bob@{domain}",
        f"BOB@{domain}",
    )
    reply = await _accept(app, settings, ids["ann"], request, _mail(domain))
    assert reply.code == 250
    assert await _queued_for(app, ids["ann"]) == ["x@outside.example"]
    assert len(await _stored(app, ids["bob"])) == 1


async def test_an_alias_that_forwards_outside_is_queued_to_its_target(app: FastAPI) -> None:
    settings = _settings()
    domain, ids = await _domain(app, settings)
    async with app.state.sessions() as session:
        await accounts.create_alias(session, f"out@{domain}", "someone@elsewhere.net")
        await session.commit()
    reply = await _accept(
        app, settings, ids["ann"], _request(f"ann@{domain}", f"out@{domain}"), _mail(domain)
    )
    assert reply.code == 250
    assert await _queued_for(app, ids["ann"]) == ["someone@elsewhere.net"]


async def test_a_full_mailbox_of_a_recipient_refuses_the_message_for_a_retry(app: FastAPI) -> None:
    settings = _settings(quota=10)
    domain, ids = await _domain(app, settings)
    reply = await _accept(
        app, settings, ids["ann"], _request(f"ann@{domain}", f"bob@{domain}"), _mail(domain)
    )
    assert reply == submission.Reply(452, "4.2.2 the mailbox is full")
    assert await _queued_for(app, ids["ann"]) == []


async def test_a_message_is_signed_with_the_domain_key_when_the_domain_has_one(
    app: FastAPI,
) -> None:
    secret = Fernet.generate_key().decode("ascii")
    settings = _settings(key_secret=SecretStr(secret))
    domain, ids = await _domain(app, settings)
    async with app.state.sessions() as session:
        row = await accounts.domain_row(session, domain)
        assert row is not None
        await domains.ensure_key(session, row, secret)
        await session.commit()
    await _accept(
        app, settings, ids["ann"], _request(f"ann@{domain}", f"bob@{domain}"), _mail(domain)
    )
    [delivered] = await _stored(app, ids["bob"])
    assert b"DKIM-Signature:" in delivered


async def test_a_domain_key_the_secret_cannot_open_sends_the_message_unsigned(app: FastAPI) -> None:
    secret = Fernet.generate_key().decode("ascii")
    other = Fernet.generate_key().decode("ascii")
    settings = _settings(key_secret=SecretStr(other))
    domain, ids = await _domain(app, settings)
    async with app.state.sessions() as session:
        row = await accounts.domain_row(session, domain)
        assert row is not None
        await domains.ensure_key(session, row, secret)
        await session.commit()
    reply = await _accept(
        app, settings, ids["ann"], _request(f"ann@{domain}", f"bob@{domain}"), _mail(domain)
    )
    assert reply.code == 250
    [delivered] = await _stored(app, ids["bob"])
    assert b"DKIM-Signature:" not in delivered


async def test_a_domain_without_a_key_sends_the_message_unsigned(app: FastAPI) -> None:
    settings = _settings(key_secret=None)
    domain, ids = await _domain(app, settings)
    await _accept(
        app, settings, ids["ann"], _request(f"ann@{domain}", f"bob@{domain}"), _mail(domain)
    )
    [delivered] = await _stored(app, ids["bob"])
    assert b"DKIM-Signature:" not in delivered


async def test_a_client_over_its_hourly_limit_gets_a_temporary_refusal(app: FastAPI) -> None:
    settings = _settings(sends_per_hour=1)
    domain, ids = await _domain(app, settings)
    request = _request(f"ann@{domain}", f"bob@{domain}")
    first = await _accept(app, settings, ids["ann"], request, _mail(domain))
    second = await _accept(app, settings, ids["ann"], request, _mail(domain))
    assert first.code == 250
    assert second == submission.Reply(
        451, "4.7.1 the sending limit for this hour is reached, try again later"
    )
