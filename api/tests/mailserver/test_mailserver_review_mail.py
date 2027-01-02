"""Review fixes of the mail policy, queue, DNS and account code, without a network or a database.

Pins: a forward that loops back into this server, notices to forged senders, a local address with
no mailbox sent back to our own server, a repeated DKIM tag that crashed the check, names that
cannot be written for DNS, values from a mail that could add words to Authentication-Results, the
Received field of each hop, a recipient given twice, a domain added without its DKIM key, and
Sieve actions that multiply a message. The database parts (greylist pruning) are checked as SQL
text.
"""

import dataclasses
import uuid
from datetime import UTC, datetime
from uuid import UUID

import httpx
import pytest
from sqlalchemy.dialects import postgresql
from sqlalchemy.ext.asyncio import AsyncSession

from app.mailserver import (
    accounts,
    backend,
    dkim,
    dmarc,
    message,
    mta_sts,
    queue,
    receiving,
    resolver,
    sieve_parse,
    sieve_run,
    spam,
    spf,
    stalwart,
    submission,
)
from app.mailserver.delivery import Failed
from app.mailserver.settings_mail import MailserverSettings
from app.mailserver.settings_stalwart import StalwartSettings
from app.mailserver.tables_mail import MailAccount, MailAlias
from tests.mailserver.fakes import (
    FakeLookup,
    fake_sessions,
    refusing_session,
)

NOW = datetime(2027, 1, 1, tzinfo=UTC)


def _sts() -> mta_sts.Sts:
    async def no_file(url: str) -> str:
        raise AssertionError("no policy file is fetched in this test")

    return mta_sts.Sts(FakeLookup(), no_file)


async def test_alias_to_a_local_address_with_no_mailbox_is_not_forwarded(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def no_mailbox(session: AsyncSession, address: accounts.Address) -> None:
        return None

    async def alias(session: AsyncSession, address: accounts.Address) -> MailAlias:
        return MailAlias(target="b@example.com")

    async def served(session: AsyncSession, domain: str) -> bool:
        return domain == "example.com"

    monkeypatch.setattr(accounts, "account_for", no_mailbox)
    monkeypatch.setattr(accounts, "alias_for", alias)
    monkeypatch.setattr(accounts, "served", served)
    assert await accounts.resolve(refusing_session(), "a@example.com") is None


async def test_alias_to_an_outside_address_is_a_forward(monkeypatch: pytest.MonkeyPatch) -> None:
    async def no_mailbox(session: AsyncSession, address: accounts.Address) -> None:
        return None

    async def alias(session: AsyncSession, address: accounts.Address) -> MailAlias:
        return MailAlias(target="x@outside.example")

    async def served(session: AsyncSession, domain: str) -> bool:
        return False

    monkeypatch.setattr(accounts, "account_for", no_mailbox)
    monkeypatch.setattr(accounts, "alias_for", alias)
    monkeypatch.setattr(accounts, "served", served)
    resolved = await accounts.resolve(refusing_session(), "a@example.com")
    assert isinstance(resolved, accounts.Forward)
    assert resolved.target == "x@outside.example"


def test_a_delete_character_is_not_allowed_in_a_local_part() -> None:
    with pytest.raises(accounts.AccountError):
        accounts.parse_address("a\x7f@example.com")
    assert accounts.parse_address("ok@example.com").local == "ok"


def job(account_id: UUID | None, sender: str = "me@example.com") -> queue.Job:
    return queue.Job(
        id=uuid.uuid4(),
        account_id=account_id,
        sender=sender,
        recipient="x@outside.example",
        raw=b"",
        notify=None,
        ret=None,
        envid=None,
        orcpt=None,
        attempts=0,
        created_at=NOW,
    )


def test_notices_go_only_to_a_signed_in_sender() -> None:
    assert queue._wanted(job(uuid.uuid4()), "FAILURE") is True
    assert queue._wanted(job(None), "FAILURE") is False
    assert queue._wanted(job(uuid.uuid4(), sender=""), "FAILURE") is False


async def test_a_local_address_with_no_mailbox_fails_instead_of_looping(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def nothing(session: AsyncSession, address: str) -> None:
        return None

    async def served(session: AsyncSession, domain: str) -> bool:
        return domain == "example.com"

    monkeypatch.setattr(accounts, "resolve", nothing)
    monkeypatch.setattr(accounts, "served", served)
    worker = queue.Worker(
        sessions=fake_sessions([]),
        settings=MailserverSettings(),
        lookup=FakeLookup(),
        sts=_sts(),
    )
    outcome = await worker._send(
        dataclasses.replace(job(uuid.uuid4()), recipient="x@example.com"), NOW
    )
    assert isinstance(outcome, Failed)
    assert outcome.reason == "no such user here"


async def test_a_dkim_key_with_a_repeated_tag_is_missing_not_a_crash() -> None:
    lookup = FakeLookup(txt={"s._domainkey.example.com": ["v=DKIM1; k=rsa; p=AAAA; p=BBBB"]})
    assert await dkim.key_record(lookup, "s", "example.com") is None


def test_non_ascii_names_are_written_for_dns_as_punycode() -> None:
    assert b"xn--bcher-kva" in resolver.encode_query("bücher.example", "TXT", 7)


def test_a_label_too_long_for_dns_is_a_dns_error_not_a_crash() -> None:
    with pytest.raises(resolver.DnsError):
        resolver.encode_query("a" * 64 + ".example", "TXT", 7)


def test_words_from_a_mail_are_cleaned_for_headers() -> None:
    assert message.word("a b;c") == "a_b_c"
    assert message.word("") == "none"


def test_received_line_is_one_line_even_with_a_crlf_in_the_name() -> None:
    value = message.received_line("mx.example", "bad\r\nBcc: x", "192.0.2.5", NOW)
    assert value.count(b"\r\n") == 1
    assert value.endswith(b"\r\n")
    assert message.received_count(value + b"From: a@remote.example\r\n\r\nhi\r\n") == 1


def test_authentication_results_cannot_gain_a_word_from_a_dkim_domain() -> None:
    text = receiving.auth_results(
        "mx.example",
        receiving.Envelope(
            ip="192.0.2.5", helo="h.example", sender="a@remote.example", recipients=()
        ),
        spf.Result("pass", "ok"),
        [dkim.Outcome("evil.example dmarc=pass", "s", "pass", "")],
        dmarc.Result("fail", "none", "", "from.example"),
        "from.example",
    )
    assert text.count(" dmarc=") == 1
    assert "\r" not in text and "\n" not in text


async def test_a_recipient_given_twice_gets_one_copy(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[str] = []
    mailbox = uuid.uuid4()

    async def allowed(
        session: AsyncSession, settings: MailserverSettings, account: MailAccount, now: datetime
    ) -> None:
        return None

    async def no_domain(session: AsyncSession, name: str) -> None:
        return None

    async def resolve(session: AsyncSession, address: str) -> accounts.Local:
        return accounts.Local(MailAccount(id=mailbox))

    async def append(
        session: AsyncSession,
        account_id: UUID,
        folder: str,
        raw: bytes,
        flags: tuple[str, ...] = (),
        when: datetime | None = None,
    ) -> None:
        calls.append(folder)

    monkeypatch.setattr(submission, "sending_allowed", allowed)
    monkeypatch.setattr(accounts, "domain_row", no_domain)
    monkeypatch.setattr(accounts, "resolve", resolve)
    monkeypatch.setattr(submission.storage, "append", append)
    request = submission.Request(
        sender="me@example.com",
        recipients=(queue.Recipient("a@example.com"), queue.Recipient("A@example.com")),
        ret=None,
        envid=None,
        client_name="client.example",
    )
    raw = (
        b"From: me@example.com\r\nTo: a@example.com\r\nDate: Tue, 01 Jan 2027 00:00:00 +0000\r\n"
        b"Message-ID: <x@example.com>\r\n\r\nhi\r\n"
    )
    reply = await submission.accept(
        refusing_session(), MailserverSettings(), MailAccount(id=uuid.uuid4()), request, raw, NOW
    )
    assert reply.code == 250
    assert calls == ["INBOX", "Sent"]


async def test_a_domain_is_not_added_without_a_key_secret() -> None:
    own = backend.OwnBackend(
        session=refusing_session(), settings=MailserverSettings(key_secret=None)
    )
    with pytest.raises(backend.BackendError):
        await own.ensure_domain("example.com")


async def test_stalwart_refuses_a_bad_address_before_any_call() -> None:
    async with httpx.AsyncClient() as http:
        client = stalwart.Stalwart(http=http, settings=StalwartSettings(), quota_bytes=1)
        with pytest.raises(stalwart.StalwartError):
            await client.create_account("bad name@example.com", "x" * 12)
        with pytest.raises(stalwart.StalwartError):
            await client.create_account("ok@example.com", "short")


def test_greylist_pruning_removes_unpassed_and_old_passed_rows() -> None:
    statement = spam.greylist_prune_query(NOW, MailserverSettings())
    sql = str(statement.compile(dialect=postgresql.dialect()))
    assert "passed_at IS NULL" in sql
    assert "passed_at IS NOT NULL" in sql
    assert "first_seen <" in sql


def test_a_script_with_too_many_folders_is_refused() -> None:
    raw = b"From: a@remote.example\r\n\r\nhi\r\n"
    envelope = sieve_run.Envelope(sender="a@remote.example", recipient="me@example.com")
    script = 'require ["fileinto"];\n' + "".join(f'fileinto "f{i}";\n' for i in range(21))
    with pytest.raises(sieve_parse.SieveError):
        sieve_run.evaluate(script, raw, envelope)


def test_a_script_with_too_many_redirects_is_refused() -> None:
    raw = b"From: a@remote.example\r\n\r\nhi\r\n"
    envelope = sieve_run.Envelope(sender="a@remote.example", recipient="me@example.com")
    script = "".join(f'redirect "x{i}@elsewhere.example";\n' for i in range(21))
    with pytest.raises(sieve_parse.SieveError):
        sieve_run.evaluate(script, raw, envelope)


def test_a_small_script_still_runs() -> None:
    raw = b"From: a@remote.example\r\n\r\nhi\r\n"
    envelope = sieve_run.Envelope(sender="a@remote.example", recipient="me@example.com")
    outcome = sieve_run.evaluate('require ["fileinto"];\nfileinto "Junk";\n', raw, envelope)
    assert outcome.stores == [("Junk", ())]
