"""SPF and DMARC decisions, with DNS answers from the fake lookup."""

from app.mailserver import dmarc, spf
from tests.mailserver.fakes import FakeLookup


async def test_ip4_range_passes_and_other_address_fails() -> None:
    lookup = FakeLookup(txt={"example.com": ["v=spf1 ip4:192.0.2.0/24 -all"]})
    assert (
        await spf.check(lookup, "192.0.2.10", "mail.example.com", "ann@example.com")
    ).status == "pass"
    assert (
        await spf.check(lookup, "198.51.100.1", "mail.example.com", "ann@example.com")
    ).status == "fail"


async def test_include_is_followed() -> None:
    lookup = FakeLookup(
        txt={
            "example.com": ["v=spf1 include:_spf.example.net -all"],
            "_spf.example.net": ["v=spf1 ip4:203.0.113.0/24 ~all"],
        }
    )
    assert (await spf.check(lookup, "203.0.113.5", "h", "ann@example.com")).status == "pass"
    assert (await spf.check(lookup, "192.0.2.1", "h", "ann@example.com")).status == "fail"


async def test_mx_mechanism_uses_the_exchange_address() -> None:
    lookup = FakeLookup(
        txt={"example.com": ["v=spf1 mx -all"]},
        mx={"example.com": [(10, "mx.example.com")]},
        addresses={"mx.example.com": ["192.0.2.25"]},
    )
    assert (await spf.check(lookup, "192.0.2.25", "h", "ann@example.com")).status == "pass"


async def test_redirect_and_no_record() -> None:
    lookup = FakeLookup(
        txt={
            "example.com": ["v=spf1 redirect=_spf.example.net"],
            "_spf.example.net": ["v=spf1 ip4:192.0.2.1 -all"],
        }
    )
    assert (await spf.check(lookup, "192.0.2.1", "h", "ann@example.com")).status == "pass"
    assert (await spf.check(FakeLookup(), "192.0.2.1", "h", "ann@example.com")).status == "none"


async def test_two_records_and_unknown_term_are_permerror() -> None:
    twice = FakeLookup(txt={"example.com": ["v=spf1 -all", "v=spf1 +all"]})
    assert (await spf.check(twice, "192.0.2.1", "h", "ann@example.com")).status == "permerror"
    unknown = FakeLookup(txt={"example.com": ["v=spf1 bogus -all"]})
    assert (await spf.check(unknown, "192.0.2.1", "h", "ann@example.com")).status == "permerror"


async def test_null_sender_checks_the_helo_name() -> None:
    lookup = FakeLookup(txt={"mail.example.com": ["v=spf1 ip4:192.0.2.9 -all"]})
    assert (await spf.check(lookup, "192.0.2.9", "mail.example.com", "")).status == "pass"


def test_expand_macros() -> None:
    values = {
        "s": "ann@example.com",
        "l": "ann",
        "v": "in-addr",
        "d": "example.com",
        "i": "192.0.2.1",
        "ir": "1.2.0.192",
    }
    assert spf.expand("%{ir}.%{v}._spf.%{d}", values) == "1.2.0.192.in-addr._spf.example.com"
    assert spf.expand("a%%b%_c%-d", values) == "a%b c%20d"


def test_broken_macro_is_refused() -> None:
    try:
        spf.expand("%{x}", {})
    except spf._Stop as stop:
        assert stop.status == "permerror"
    else:
        raise AssertionError("an unknown macro must be refused")


async def test_dmarc_passes_on_aligned_spf() -> None:
    lookup = FakeLookup(txt={"_dmarc.example.com": ["v=DMARC1; p=reject"]})
    result = await dmarc.evaluate(lookup, "example.com", "pass", "example.com", [], "m1")
    assert result.result == "pass"


async def test_dmarc_passes_on_aligned_dkim() -> None:
    lookup = FakeLookup(txt={"_dmarc.example.com": ["v=DMARC1; p=reject"]})
    result = await dmarc.evaluate(
        lookup, "example.com", "fail", "other.net", [("example.com", "pass")], "m1"
    )
    assert result.result == "pass"


async def test_dmarc_fail_gives_the_policy_disposition() -> None:
    lookup = FakeLookup(txt={"_dmarc.example.com": ["v=DMARC1; p=reject"]})
    result = await dmarc.evaluate(lookup, "example.com", "pass", "other.net", [], "m1")
    assert (result.result, result.disposition) == ("fail", "reject")


async def test_dmarc_uses_the_organisational_domain_when_needed() -> None:
    lookup = FakeLookup(txt={"_dmarc.example.com": ["v=DMARC1; p=quarantine; sp=none"]})
    result = await dmarc.evaluate(lookup, "mail.example.com", "fail", "x.net", [], "m1")
    assert result.disposition == "none"
    assert result.result == "fail"


async def test_dmarc_missing_from_is_permerror_and_bad_policy_too() -> None:
    assert (await dmarc.evaluate(FakeLookup(), None, "none", None, [], "m")).result == "permerror"
    bad = FakeLookup(txt={"_dmarc.example.com": ["v=DMARC1; p=maybe"]})
    assert (await dmarc.evaluate(bad, "example.com", "none", None, [], "m")).result == "permerror"


def test_parse_policy_defaults_and_pct() -> None:
    policy = dmarc.parse("example.com", "v=DMARC1; p=quarantine; pct=50; rua=mailto:a@example.com")
    assert (policy.p, policy.sp, policy.pct, policy.adkim) == ("quarantine", "quarantine", 50, "r")
    assert policy.rua == ("mailto:a@example.com",)


def test_sampling_is_stable_for_a_seed() -> None:
    assert dmarc.sampled("m", 100) is True
    assert dmarc.sampled("m", 0) is False
    assert dmarc.sampled("same", 40) == dmarc.sampled("same", 40)
