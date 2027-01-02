"""MTA-STS, spam rules, bounces, queue timing, SMTP helpers and settings, without a network or
database."""

import base64
import dataclasses
import uuid
from datetime import UTC, datetime, timedelta

import pytest

from app.mailserver import bounce, mta_sts, queue, smtpd, spam
from app.mailserver.settings_mail import MailserverSettings
from tests.mailserver.fakes import FakeLookup

NOW = datetime(2027, 1, 1, tzinfo=UTC)
POLICY = "version: STSv1\nmode: enforce\nmx: *.example.com\nmax_age: 86400\n"


def test_parse_policy_and_refuse_bad_ones() -> None:
    policy = mta_sts.parse_policy(POLICY)
    assert (policy.mode, policy.mx, policy.max_age) == ("enforce", ("*.example.com",), 86400)
    for bad in [
        "version: STSv2\nmode: enforce\nmx: a\n",
        "version: STSv1\nmode: maybe\nmx: a\n",
        "version: STSv1\nmode: enforce\n",
    ]:
        with pytest.raises(mta_sts.PolicyError):
            mta_sts.parse_policy(bad)


def test_wildcard_matches_one_label_only() -> None:
    policy = mta_sts.parse_policy(POLICY)
    assert mta_sts.mx_allowed(policy, "mx1.example.com.")
    assert not mta_sts.mx_allowed(policy, "a.b.example.com")
    assert not mta_sts.mx_allowed(policy, "evil.net")


def test_record_id_needs_one_v1_record() -> None:
    assert mta_sts.record_id(["v=STSv1; id=20270101"]) == "20270101"
    assert mta_sts.record_id(["v=STSv1; id=1", "v=STSv1; id=2"]) is None
    assert mta_sts.record_id(["v=STSv1;"]) is None


async def test_sts_caches_until_the_id_changes() -> None:
    calls: list[str] = []

    async def fetch(url: str) -> str:
        calls.append(url)
        return POLICY

    lookup = FakeLookup(txt={"_mta-sts.example.com": ["v=STSv1; id=1"]})
    sts = mta_sts.Sts(lookup, fetch, clock=lambda: NOW.timestamp())
    first = await sts.policy("example.com")
    assert first is not None and first.mode == "enforce"
    second = await sts.policy("example.com")
    assert second is not None and second.mode == "enforce"
    assert len(calls) == 1
    lookup.texts["_mta-sts.example.com"] = ["v=STSv1; id=2"]
    await sts.policy("example.com")
    assert len(calls) == 2


async def test_sts_without_record_or_with_bad_file_is_none() -> None:
    async def no_file(url: str) -> str:
        return ""

    sts = mta_sts.Sts(FakeLookup(), no_file)
    assert await sts.policy("example.com") is None


def test_spam_rules_and_score() -> None:
    raw = b"Subject: BUY NOW FOR MONEY\r\n\r\nbody\r\n"
    reasons = [reason for _, reason in spam.content_rules(raw)]
    assert "no From header" in reasons
    assert "subject is all capitals" in reasons
    settings = MailserverSettings()
    evidence = spam.Evidence(
        ip="192.0.2.1",
        helo="localhost",
        sender="x@y.net",
        recipient="a@example.com",
        from_domain=None,
        spf="fail",
        dkim=(),
        dmarc_disposition="reject",
        arc="none",
        raw=raw,
    )
    verdict = spam.score(evidence, settings)
    assert verdict.action == "reject"
    assert "DMARC says reject" in verdict.reasons


def test_greylist_key_groups_by_network() -> None:
    assert spam.greylist_key("192.0.2.1", "a@x.net", "b@example.com") == spam.greylist_key(
        "192.0.2.200", "A@x.net", "B@example.com"
    )
    assert spam.greylist_key("192.0.2.1", "a@x.net", "b@example.com") != spam.greylist_key(
        "192.0.3.1", "a@x.net", "b@example.com"
    )


def test_bounce_notice_has_the_status_and_the_original() -> None:
    original = b"Subject: hi\r\n\r\nbody\r\n"
    notice = bounce.build(
        action="failed",
        hostname="mail.example.com",
        recipient="bob@example.net",
        sender="ann@example.com",
        orcpt=None,
        diagnostic="550 no such user",
        original=original,
        ret="FULL",
        arrival=NOW,
        now=NOW,
    )
    assert b"Status: 5.0.0" in notice
    assert b"Final-Recipient: rfc822; bob@example.net" in notice
    assert original in notice
    assert b"\r\n" in notice and b"\n\n" not in notice


def test_bounce_headers_only_and_bad_action() -> None:
    notice = bounce.build(
        action="delayed",
        hostname="h.example",
        recipient="b@x.net",
        sender="a@e.com",
        orcpt="rfc822;b@x.net",
        diagnostic="451 later",
        original=b"A: 1\r\n\r\nsecret body\r\n",
        ret="HDRS",
        arrival=NOW,
        now=NOW,
    )
    assert b"secret body" not in notice
    assert b"Original-Recipient: rfc822;b@x.net" in notice
    with pytest.raises(ValueError):
        bounce.build(
            action="other",
            hostname="h",
            recipient="a@b.c",
            sender="a@b.c",
            orcpt=None,
            diagnostic="",
            original=b"",
            ret=None,
            arrival=NOW,
            now=NOW,
        )


def test_retry_schedule_and_notify_defaults() -> None:
    assert queue.retry_at(1, NOW) == NOW + timedelta(minutes=5)
    assert queue.retry_at(99, NOW) == NOW + timedelta(minutes=360)
    job = queue.Job(
        id=uuid.uuid4(),
        account_id=uuid.uuid4(),
        sender="a@b.c",
        recipient="x@y.z",
        raw=b"",
        notify=None,
        ret=None,
        envid=None,
        orcpt=None,
        attempts=0,
        created_at=NOW,
    )
    assert queue._wanted(job, "FAILURE")
    assert not queue._wanted(job, "SUCCESS")
    assert not queue._wanted(dataclasses.replace(job, sender=""), "FAILURE")


def test_smtp_helpers_parse_parameters_and_credentials() -> None:
    assert smtpd._params("SIZE=5 BODY=8BITMIME") == {"SIZE": "5", "BODY": "8BITMIME"}
    assert smtpd._notify("success,failure") == "FAILURE,SUCCESS"
    assert smtpd._notify("NEVER,SUCCESS") is None
    assert smtpd._notify("") is None
    token = base64.b64encode(b"\x00ann@example.com\x00secret-pass").decode()
    assert smtpd._plain(token) == ("ann@example.com", "secret-pass")
    assert smtpd._plain("!!") == (None, None)
    assert smtpd._decode(base64.b64encode(b"x").decode()) == "x"
    assert smtpd._decode("%%") is None


def test_settings_are_off_and_local_by_default() -> None:
    settings = MailserverSettings(_env_file=None)  # pyright: ignore[reportCallIssue]
    assert settings.enabled is False
    assert settings.host == "127.0.0.1"
    assert settings.smtp_port == 2525
    assert settings.max_message_bytes == 25_000_000


def test_make_context_needs_both_files() -> None:
    assert smtpd.make_context(MailserverSettings(_env_file=None)) is None  # pyright: ignore[reportCallIssue]
