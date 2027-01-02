"""SPF (RFC 7208) against a fake DNS: each mechanism, each limit and each macro the checks use.

A test says what the answer must be for one sender and one connecting address. The DNS names
that are not listed have no records.
"""

import ipaddress

from app.mailserver import spf
from app.mailserver.resolver import DnsError
from tests.mailserver.fakes import FakeLookup

IP = "192.0.2.10"


class FailingLookup(FakeLookup):
    async def addresses(self, name: str) -> list[ipaddress.IPv4Address | ipaddress.IPv6Address]:
        raise DnsError("the DNS server did not answer")


async def check(lookup: FakeLookup, ip: str = IP) -> spf.Result:
    return await spf.check(lookup, ip, "mail.example.com", "ann@example.com")


async def test_an_a_mechanism_passes_the_address_of_the_sender_domain() -> None:
    lookup = FakeLookup(txt={"example.com": ["v=spf1 a -all"]}, addresses={"example.com": [IP]})
    assert await check(lookup) == spf.Result("pass", "matched a")
    assert (await check(lookup, ip="198.51.100.7")).status == "fail"


async def test_an_a_mechanism_with_a_prefix_matches_the_whole_network() -> None:
    lookup = FakeLookup(
        txt={"example.com": ["v=spf1 a:mail.example.com/24 -all"]},
        addresses={"mail.example.com": ["192.0.2.200"]},
    )
    assert (await check(lookup)).status == "pass"
    assert (await check(lookup, ip="192.0.3.10")).status == "fail"


async def test_an_a_mechanism_never_matches_an_address_of_the_other_ip_version() -> None:
    lookup = FakeLookup(
        txt={"example.com": ["v=spf1 a -all"]}, addresses={"example.com": ["2001:db8::1"]}
    )
    assert (await check(lookup)).status == "fail"


async def test_an_mx_mechanism_passes_the_address_of_an_exchange() -> None:
    lookup = FakeLookup(
        txt={"example.com": ["v=spf1 mx -all"]},
        mx={"example.com": [(10, "mx.example.net")]},
        addresses={"mx.example.net": [IP]},
    )
    assert (await check(lookup)).status == "pass"


async def test_more_than_ten_mx_names_is_a_permanent_error() -> None:
    exchanges = [(i, f"mx{i}.example.net") for i in range(11)]
    lookup = FakeLookup(txt={"example.com": ["v=spf1 mx -all"]}, mx={"example.com": exchanges})
    assert await check(lookup) == spf.Result("permerror", "more than 10 MX names")


async def test_an_exists_mechanism_passes_when_the_expanded_name_has_an_ipv4_address() -> None:
    lookup = FakeLookup(
        txt={"example.com": ["v=spf1 exists:%{i}.rbl.example -all"]},
        addresses={"192.0.2.10.rbl.example": ["127.0.0.2"]},
    )
    assert (await check(lookup)).status == "pass"


async def test_an_exists_mechanism_ignores_a_name_with_only_an_ipv6_address() -> None:
    lookup = FakeLookup(
        txt={"example.com": ["v=spf1 exists:%{i}.rbl.example -all"]},
        addresses={"192.0.2.10.rbl.example": ["2001:db8::2"]},
    )
    assert (await check(lookup)).status == "fail"


async def test_an_ipv6_client_is_expanded_into_dotted_nibbles() -> None:
    nibbles = ".".join("20010db8000000000000000000000001")
    lookup = FakeLookup(
        txt={"example.com": ["v=spf1 exists:%{i}.rbl.example -all"]},
        addresses={f"{nibbles}.rbl.example": ["127.0.0.2"]},
    )
    assert (await check(lookup, ip="2001:db8::1")).status == "pass"


async def test_a_ptr_name_in_the_domain_that_resolves_back_to_the_client_passes() -> None:
    lookup = FakeLookup(
        txt={"example.com": ["v=spf1 ptr:example.com -all"]},
        ptr={IP: ["mail.example.com."]},
        addresses={"mail.example.com.": [IP]},
    )
    assert (await check(lookup)).status == "pass"


async def test_a_ptr_name_that_does_not_resolve_back_to_the_client_does_not_pass() -> None:
    lookup = FakeLookup(
        txt={"example.com": ["v=spf1 ptr:example.com -all"]},
        ptr={IP: ["mail.example.com."]},
        addresses={"mail.example.com.": ["192.0.2.99"]},
    )
    assert (await check(lookup)).status == "fail"


async def test_a_ptr_name_outside_the_domain_is_skipped() -> None:
    lookup = FakeLookup(
        txt={"example.com": ["v=spf1 ptr:example.com -all"]},
        ptr={IP: ["host.other.example."]},
        addresses={"host.other.example": [IP]},
    )
    assert (await check(lookup)).status == "fail"


async def test_a_dns_failure_while_checking_an_address_is_a_temporary_error() -> None:
    lookup = FailingLookup(txt={"example.com": ["v=spf1 a -all"]})
    assert await check(lookup) == spf.Result("temperror", "the DNS server did not answer")


async def test_more_than_two_empty_dns_answers_is_a_permanent_error() -> None:
    lookup = FakeLookup(txt={"example.com": ["v=spf1 a:x1.example a:x2.example a:x3.example -all"]})
    assert await check(lookup) == spf.Result("permerror", "more than 2 empty DNS answers")


async def test_more_than_ten_dns_terms_is_a_permanent_error() -> None:
    terms = " ".join(f"a:h{i}.example" for i in range(11))
    lookup = FakeLookup(
        txt={"example.com": [f"v=spf1 {terms} -all"]},
        addresses={f"h{i}.example": ["192.0.2.99"] for i in range(11)},
    )
    assert await check(lookup) == spf.Result("permerror", "more than 10 DNS lookups")


async def test_a_term_that_is_not_valid_is_a_permanent_error() -> None:
    lookup = FakeLookup(txt={"example.com": ["v=spf1 %bad -all"]})
    assert await check(lookup) == spf.Result("permerror", "a term is not valid")


async def test_an_unknown_mechanism_is_a_permanent_error() -> None:
    lookup = FakeLookup(txt={"example.com": ["v=spf1 frob:x -all"]})
    assert await check(lookup) == spf.Result("permerror", "the mechanism is not known")


async def test_a_repeated_redirect_is_a_permanent_error() -> None:
    lookup = FakeLookup(txt={"example.com": ["v=spf1 redirect=a.example redirect=b.example"]})
    assert await check(lookup) == spf.Result("permerror", "the modifier redirect is repeated")


async def test_an_ip4_term_without_an_address_is_a_permanent_error() -> None:
    lookup = FakeLookup(txt={"example.com": ["v=spf1 ip4 -all"]})
    assert await check(lookup) == spf.Result("permerror", "the address is missing")


async def test_an_ip4_term_with_a_network_that_is_not_valid_is_a_permanent_error() -> None:
    lookup = FakeLookup(txt={"example.com": ["v=spf1 ip4:192.0.2.0/99 -all"]})
    assert await check(lookup) == spf.Result("permerror", "a network is not valid")


async def test_a_prefix_length_that_is_not_a_number_is_a_permanent_error() -> None:
    lookup = FakeLookup(txt={"example.com": ["v=spf1 a:example.com/abc -all"]})
    assert await check(lookup) == spf.Result("permerror", "the prefix length is not valid")


async def test_a_prefix_length_that_is_too_long_is_a_permanent_error() -> None:
    v4 = FakeLookup(txt={"example.com": ["v=spf1 a:example.com/33 -all"]})
    assert await check(v4) == spf.Result("permerror", "the prefix length is too long")
    v6 = FakeLookup(txt={"example.com": ["v=spf1 a:example.com//129 -all"]})
    assert await check(v6) == spf.Result("permerror", "the prefix length is too long")


async def test_an_include_whose_record_ends_in_a_permanent_error_is_a_permanent_error() -> None:
    lookup = FakeLookup(
        txt={
            "example.com": ["v=spf1 include:inc.example -all"],
            "inc.example": ["v=spf1 redirect=nowhere.example"],
        }
    )
    assert await check(lookup) == spf.Result("permerror", "the redirect target has no SPF record")


async def test_an_include_passes_when_the_included_record_passes() -> None:
    lookup = FakeLookup(
        txt={
            "example.com": ["v=spf1 include:_spf.example.net -all"],
            "_spf.example.net": ["v=spf1 ip4:192.0.2.0/24 -all"],
        }
    )
    assert await check(lookup) == spf.Result("pass", "matched include")
    assert (await check(lookup, ip="198.51.100.7")).status == "fail"


async def test_a_redirect_takes_the_result_of_the_target_record() -> None:
    lookup = FakeLookup(
        txt={
            "example.com": ["v=spf1 redirect=other.example"],
            "other.example": [f"v=spf1 ip4:{IP} -all"],
        }
    )
    assert (await check(lookup)).status == "pass"


async def test_a_redirect_to_a_domain_without_a_record_is_a_permanent_error() -> None:
    lookup = FakeLookup(txt={"example.com": ["v=spf1 redirect=nowhere.example"]})
    assert await check(lookup) == spf.Result("permerror", "the redirect target has no SPF record")


async def test_a_record_that_matches_no_term_is_neutral() -> None:
    lookup = FakeLookup(txt={"example.com": ["v=spf1 ip4:203.0.113.0/24"]})
    assert await check(lookup) == spf.Result("neutral", "no term matched")


async def test_a_macro_that_is_not_valid_is_a_permanent_error() -> None:
    lookup = FakeLookup(txt={"example.com": ["v=spf1 exists:%{x}.example -all"]})
    assert await check(lookup) == spf.Result("permerror", "a macro is not valid")


async def test_a_null_sender_is_checked_by_the_helo_name() -> None:
    lookup = FakeLookup(txt={"mail.example.com": [f"v=spf1 ip4:{IP} -all"]})
    result = await spf.check(lookup, IP, "mail.example.com", "")
    assert result == spf.Result("pass", "matched ip4")


async def test_a_sender_with_neither_domain_nor_helo_name_has_no_result() -> None:
    result = await spf.check(FakeLookup(), IP, "", "")
    assert result == spf.Result("none", "no domain to check")


def test_macro_escapes_give_a_percent_sign_a_space_and_an_encoded_space() -> None:
    assert spf.expand("a%%b%_c%-d", {}) == "a%b c%20d"


def test_macro_digits_keep_the_last_parts_of_the_domain() -> None:
    assert spf.expand("%{d2}", {"d": "a.b.example.com"}) == "example.com"


def test_reverse_macro_reverses_the_parts_of_the_domain() -> None:
    assert spf.expand("%{dr}", {"d": "a.example.com"}) == "com.example.a"


class FailingTxtLookup(FakeLookup):
    async def txt(self, name: str) -> list[str]:
        raise DnsError("the DNS server did not answer")


async def test_a_dns_failure_while_reading_the_record_is_a_temporary_error() -> None:
    result = await spf.check(FailingTxtLookup(), IP, "mail.example.com", "ann@example.com")
    assert result == spf.Result("temperror", "the DNS server did not answer")
