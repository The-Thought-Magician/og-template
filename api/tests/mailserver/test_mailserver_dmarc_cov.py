"""DMARC paths the other DMARC tests do not reach: alignment without an identifier and in strict
mode, records that are refused (wrong start, repeated tags, unknown policies, bad pct, two records),
a DNS error while the policy is read, a mail with no DMARC record, and a failed mail that steps down
one disposition when only part of the mail is sampled."""

import re

import pytest

from app.mailserver import dmarc
from app.mailserver.resolver import DnsError
from tests.mailserver.fakes import FakeLookup


class BrokenLookup(FakeLookup):
    async def txt(self, name: str) -> list[str]:
        raise DnsError("the resolver timed out")


def test_relaxed_alignment_needs_an_identifier() -> None:
    assert dmarc.aligned("r", None, "example.com") is False
    assert dmarc.aligned("r", "", "example.com") is False


def test_strict_alignment_needs_the_same_domain() -> None:
    assert dmarc.aligned("s", "example.com.", "example.com") is True
    assert dmarc.aligned("s", "mail.example.com", "example.com") is False


def test_record_must_start_with_the_version() -> None:
    with pytest.raises(
        dmarc.PolicyError, match=re.escape("the record does not start with v=DMARC1")
    ):
        dmarc.parse("example.com", "v=spf1 -all")


def test_repeated_tag_is_refused() -> None:
    with pytest.raises(dmarc.PolicyError, match=re.escape("the tag p is repeated")):
        dmarc.parse("example.com", "v=DMARC1; p=none; p=reject")


def test_unknown_subdomain_policy_is_refused() -> None:
    with pytest.raises(dmarc.PolicyError, match=re.escape("the policy sp is not known")):
        dmarc.parse("example.com", "v=DMARC1; p=none; sp=maybe")


def test_alignment_mode_other_than_r_or_s_is_refused() -> None:
    with pytest.raises(dmarc.PolicyError, match=re.escape("adkim and aspf must be r or s")):
        dmarc.parse("example.com", "v=DMARC1; p=none; adkim=x")


def test_pct_that_is_not_a_number_is_refused() -> None:
    with pytest.raises(dmarc.PolicyError, match=re.escape("pct is not a number")):
        dmarc.parse("example.com", "v=DMARC1; p=none; pct=half")


def test_pct_above_100_is_refused() -> None:
    with pytest.raises(dmarc.PolicyError, match=re.escape("pct is out of range")):
        dmarc.parse("example.com", "v=DMARC1; p=none; pct=101")


async def test_two_dmarc_records_are_a_permerror() -> None:
    lookup = FakeLookup(
        txt={"_dmarc.example.com": ["v=DMARC1; p=none", "v=DMARC1; p=reject"]},
    )
    result = await dmarc.evaluate(lookup, "example.com", "none", None, [], "seed")
    assert result.result == "permerror"
    assert result.reason == "more than one DMARC record"


async def test_dns_error_reading_the_policy_is_a_temperror() -> None:
    result = await dmarc.evaluate(BrokenLookup(), "example.com", "none", None, [], "seed")
    assert result.result == "temperror"
    assert result.reason == "the resolver timed out"
    assert result.from_domain == "example.com"


async def test_mail_with_no_dmarc_record_has_none_result() -> None:
    result = await dmarc.evaluate(FakeLookup(), "example.com", "none", None, [], "seed")
    assert result.result == "none"
    assert result.reason == "no DMARC record"


async def test_failed_mail_uses_the_policy_when_every_sample_is_taken() -> None:
    lookup = FakeLookup(txt={"_dmarc.example.com": ["v=DMARC1; p=reject"]})
    result = await dmarc.evaluate(lookup, "example.com", "fail", None, [], "seed")
    assert result.result == "fail"
    assert result.disposition == "reject"


async def test_unsampled_failed_mail_steps_down_one_disposition() -> None:
    reject = FakeLookup(txt={"_dmarc.example.com": ["v=DMARC1; p=reject; pct=0"]})
    quarantine = FakeLookup(txt={"_dmarc.example.com": ["v=DMARC1; p=quarantine; pct=0"]})
    stepped = await dmarc.evaluate(reject, "example.com", "fail", None, [], "seed")
    last = await dmarc.evaluate(quarantine, "example.com", "fail", None, [], "seed")
    assert stepped.disposition == "quarantine"
    assert last.disposition == "none"


async def test_subdomain_mail_uses_the_subdomain_policy() -> None:
    lookup = FakeLookup(txt={"_dmarc.example.com": ["v=DMARC1; p=none; sp=reject"]})
    result = await dmarc.evaluate(lookup, "mail.example.com", "fail", None, [], "seed")
    assert result.result == "fail"
    assert result.disposition == "reject"
