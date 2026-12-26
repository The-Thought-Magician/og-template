"""What each DNS platform must refuse or keep, so no record is lost or changed by accident."""

import json
import re
from collections.abc import Callable
from typing import Any
from urllib.parse import parse_qs

import httpx
import pytest
from samples import load_sample, platform, use_settings
from test_dns_platforms import google_account

from app.platforms import PlatformError
from app.platforms.dns import Change, Dns, DnsRefused, Record, relative

__all__ = ["google_account"]
ZONE = "example.com"
ADD = Change(None, Record("new", "A", "192.0.2.50"))


class Fake:
    """Answers each request with what `answer` says, and keeps the requests."""

    def __init__(self, answer: Callable[[httpx.Request], httpx.Response]) -> None:
        self.answer = answer
        self.requests: list[httpx.Request] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        if "oauth2" in str(request.url):
            return httpx.Response(200, json={"access_token": "test-access", "expires_in": 3600})
        return self.answer(request)

    @property
    def sent(self) -> list[httpx.Request]:
        return [r for r in self.requests if "oauth2" not in str(r.url)]


def connect(name: str, fake: Fake, monkeypatch: pytest.MonkeyPatch) -> Dns:
    use_settings(monkeypatch, load_sample("dns", name))
    return platform("dns", name).connect(httpx.AsyncClient(transport=httpx.MockTransport(fake)))


def answers(*bodies: object) -> Fake:
    """One JSON or text answer per request, in turn."""
    waiting = list(bodies)

    def answer(_: httpx.Request) -> httpx.Response:
        body = waiting.pop(0)
        if isinstance(body, str):
            return httpx.Response(200, text=body)
        return httpx.Response(200, json=body)

    return Fake(answer)


# Namecheap: one write replaces the whole zone.

HOST = (
    '<host HostId="1" Name="www" Type="A" Address="192.0.2.1" MXPref="10" TTL="1800" '
    'AssociatedAppTitle="" FriendlyName="" IsActive="true" IsDDNSEnabled="false" />'
)


def zone_xml(
    hosts: str = HOST,
    email_type: str | None = "FWD",
    ours: str = "true",
    domain: str = ZONE,
) -> str:
    email = f'EmailType="{email_type}" ' if email_type is not None else ""
    return (
        '<ApiResponse Status="OK" xmlns="http://api.namecheap.com/xml.response"><CommandResponse>'
        f'<DomainDNSGetHostsResult Domain="{domain}" {email}IsUsingOurDNS="{ours}">{hosts}'
        "</DomainDNSGetHostsResult></CommandResponse></ApiResponse>"
    )


def saved(success: str = "true") -> str:
    return (
        '<ApiResponse Status="OK" xmlns="http://api.namecheap.com/xml.response"><CommandResponse>'
        f'<DomainDNSSetHostsResult Domain="{ZONE}" IsSuccess="{success}" />'
        "</CommandResponse></ApiResponse>"
    )


def host(**changes: str) -> str:
    text = HOST
    for name, value in changes.items():
        text, count = re.subn(rf'\b{name}="[^"]*"', f'{name}="{value}"', text)
        if not count:
            text = text.replace("<host ", f'<host {name}="{value}" ')
    return text


def commands(fake: Fake) -> list[str]:
    return [parse_qs(r.content.decode())["Command"][0].rsplit(".", 1)[1] for r in fake.sent]


@pytest.mark.parametrize(
    ("xml", "reason"),
    [
        (zone_xml(host(NewSetting="1")), "a setting this command does not know"),
        (zone_xml(host(Type="CAA")), "type CAA"),
        (zone_xml(host(Type="FRAME")), "type FRAME"),
        (zone_xml(host(IsActive="false")), "switched off"),
        (zone_xml(host(IsDDNSEnabled="true")), "dynamic DNS"),
        (zone_xml(host(FriendlyName="Mail")), "friendly name"),
        (zone_xml(host(Type="MX")), "would drop the MX record"),
        (zone_xml(host(Type="MXE"), email_type="FWD"), "would drop the MXE record"),
        (zone_xml(email_type="NEW"), "EmailType NEW"),
        (zone_xml(email_type=None), "EmailType nothing"),
        (zone_xml(HOST + "<other />"), "cannot read"),
        (zone_xml(host(Address="")), "cannot read"),
        (zone_xml(host(TTL="")), "cannot read"),
        (zone_xml(host(Type="MX", MXPref=""), email_type="MX"), "cannot read"),
        (zone_xml(""), "no records were read"),
    ],
)
async def test_namecheap_writes_nothing_it_could_not_give_back_exactly(
    xml: str, reason: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    fake = answers(xml)
    with pytest.raises(DnsRefused, match=reason):
        await connect("namecheap", fake, monkeypatch).apply(ZONE, ADD)
    assert commands(fake) == ["getHosts"]


@pytest.mark.parametrize(
    ("change", "reason"),
    [
        (Change(None, Record("@", "MX", "mail.example.com.", priority=10)), "would drop the MX"),
        (Change(None, Record("@", "MX", "mail.example.com.")), "needs --priority"),
        (Change(None, Record("@", "CAA", "0 issue ca.example.net")), "CAA records cannot"),
        (Change(Record("www", "A", "192.0.2.1", 1800), None), "remove every record"),
        (Change(Record("www", "A", "192.0.2.99", 1800), None), "changed since the plan"),
        (Change(None, Record("www", "A", "192.0.2.1")), "already there"),
    ],
)
async def test_namecheap_refuses_a_change_it_cannot_make(
    change: Change, reason: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    fake = answers(zone_xml())
    with pytest.raises(DnsRefused, match=reason):
        await connect("namecheap", fake, monkeypatch).apply(ZONE, change)
    assert commands(fake) == ["getHosts"]


@pytest.mark.parametrize(
    ("xml", "error"),
    [
        (zone_xml(ours="false"), DnsRefused),
        (zone_xml(domain="other.com"), PlatformError),
        ('<ApiResponse Status="OK" />', PlatformError),
        ("<html>not xml", PlatformError),
    ],
)
async def test_namecheap_reads_only_an_answer_for_this_zone(
    xml: str, error: type[Exception], monkeypatch: pytest.MonkeyPatch
) -> None:
    with pytest.raises(error):
        await connect("namecheap", answers(xml), monkeypatch).records(ZONE)


@pytest.mark.parametrize(
    ("errors", "code"),
    [('<Errors><Error Number="2019166">no</Error></Errors>', "2019166"), ("", "unexpected_answer")],
)
async def test_a_namecheap_refusal_with_status_200_is_an_error(
    errors: str, code: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    xml = f'<ApiResponse Status="ERROR" xmlns="http://api.namecheap.com/xml.response">{errors}</ApiResponse>'
    with pytest.raises(PlatformError) as caught:
        await connect("namecheap", answers(xml), monkeypatch).records(ZONE)
    assert caught.value.code == code


async def test_namecheap_reports_a_write_that_was_not_saved(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fake = answers(zone_xml(), saved("false"))
    with pytest.raises(PlatformError, match="not_saved"):
        await connect("namecheap", fake, monkeypatch).apply(ZONE, ADD)


@pytest.mark.parametrize(
    "after", [zone_xml(), zone_xml(HOST + host(Name="new", Address="192.0.2.50"), "NONE")]
)
async def test_namecheap_reads_again_and_says_when_the_zone_is_not_as_sent(
    after: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    fake = answers(zone_xml(), saved(), after)
    with pytest.raises(DnsRefused, match="not what was sent"):
        await connect("namecheap", fake, monkeypatch).apply(ZONE, ADD)


async def test_namecheap_keeps_every_record_the_email_type_and_a_two_part_ending(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    preset = host(Name="@", Type="TXT", Address="v=spf1 ~all", AssociatedAppTitle="FWD")
    before = zone_xml(HOST + preset, domain="example.co.uk")
    after = zone_xml(
        HOST + preset + host(Name="new", Address="192.0.2.50", TTL="1799"), domain="example.co.uk"
    )
    fake = answers(before, saved(), after)
    await connect("namecheap", fake, monkeypatch).apply("example.co.uk", ADD)
    form = parse_qs(fake.sent[1].content.decode())
    assert (form["SLD"], form["TLD"], form["EmailType"]) == (["example"], ["co.uk"], ["FWD"])
    assert [form[f"HostName{n}"][0] for n in (1, 2, 3)] == ["www", "@", "new"]
    assert form["Address2"] == ["v=spf1 ~all"]
    assert "ApiKey" not in str(fake.sent[1].url)


async def test_namecheap_needs_a_registered_domain(monkeypatch: pytest.MonkeyPatch) -> None:
    fake = answers()
    with pytest.raises(DnsRefused, match="registered domain"):
        await connect("namecheap", fake, monkeypatch).records("localhost")
    assert not fake.requests


# Platforms that write one record at a time.


def cloudflare_page(rows: list[dict[str, Any]], pages: int = 1) -> dict[str, Any]:
    return {"success": True, "result": rows, "result_info": {"total_pages": pages}}


def row(number: int, name: str, kind: str = "A", content: str = "192.0.2.1") -> dict[str, Any]:
    full = ZONE if name == "@" else f"{name}.{ZONE}"
    return {"id": str(number), "name": full, "type": kind, "content": content, "ttl": 300}


async def test_cloudflare_follows_pages_and_sends_the_mx_priority(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    mx = row(2, "@", "MX", "mail.example.com") | {"priority": 10}
    pages = [cloudflare_page([row(1, "www")], 2), cloudflare_page([mx], 2)]
    fake = answers(*pages, *pages, {"success": True})
    dns = connect("cloudflare", fake, monkeypatch)
    assert [r.priority for r in await dns.records(ZONE)] == [None, 10]
    before = Record("@", "MX", "mail.example.com", 300, 10)
    await dns.apply(ZONE, Change(before, Record("@", "MX", "mail.example.com", None, 20)))
    assert json.loads(fake.sent[-1].content) == {"content": "mail.example.com", "priority": 20}


async def test_cloudflare_adds_an_mx_with_an_automatic_ttl(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fake = answers(cloudflare_page([]), {"success": True})
    new = Record("@", "MX", "mail.example.com", priority=10)
    await connect("cloudflare", fake, monkeypatch).apply(ZONE, Change(None, new))
    assert json.loads(fake.sent[-1].content)["ttl"] == 1
    assert json.loads(fake.sent[-1].content)["priority"] == 10


@pytest.mark.parametrize(
    "answer", [{"success": False}, cloudflare_page([{"id": "1"}])], ids=["refused", "shape"]
)
async def test_cloudflare_refusals_and_odd_answers_are_errors(
    answer: object, monkeypatch: pytest.MonkeyPatch
) -> None:
    with pytest.raises(PlatformError):
        await connect("cloudflare", answers(answer), monkeypatch).records(ZONE)


async def test_a_record_of_another_zone_is_refused(monkeypatch: pytest.MonkeyPatch) -> None:
    other = row(1, "www") | {"name": "www.other.org"}
    with pytest.raises(DnsRefused, match="outside this zone"):
        await connect("cloudflare", answers(cloudflare_page([other])), monkeypatch).records(ZONE)
    assert relative("Example.COM.", ZONE) == "@"


@pytest.mark.parametrize(
    ("change", "reason"),
    [
        (Change(None, Record("a", "SRV", "x")), "SRV records cannot be written"),
        (Change(None, Record("@", "MX", "mail.example.com")), "needs --priority"),
        (Change(Record("www", "A", "192.0.2.1", 300), None), "Two records look the same"),
    ],
)
async def test_a_single_record_platform_refuses_what_it_cannot_do_exactly(
    change: Change, reason: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    fake = answers(cloudflare_page([row(1, "www"), row(2, "www")]))
    with pytest.raises(DnsRefused, match=reason):
        await connect("cloudflare", fake, monkeypatch).apply(ZONE, change)
    assert all(r.method == "GET" for r in fake.sent)


async def test_digitalocean_follows_pages_only_on_its_own_host(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    one = {"id": 1, "type": "MX", "name": "@", "data": "mail.", "ttl": 60, "priority": 5}
    following = "https://api.digitalocean.com/v2/domains/example.com/records?page=2"
    pages = [
        {"domain_records": [one], "links": {"pages": {"next": following}}},
        {"domain_records": [], "links": {}},
    ]
    found = await connect("digitalocean", answers(*pages), monkeypatch).records(ZONE)
    assert [r.priority for r in found] == [5]
    hostile = {"domain_records": [], "links": {"pages": {"next": "https://evil.example/"}}}
    fake = answers(hostile)
    with pytest.raises(PlatformError):
        await connect("digitalocean", fake, monkeypatch).records(ZONE)
    assert len(fake.requests) == 1


async def test_digitalocean_sends_an_mx_priority_and_refuses_an_odd_answer(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fake = answers({"domain_records": [], "links": {}}, {})
    new = Record("@", "MX", "mail.example.com.", priority=10)
    await connect("digitalocean", fake, monkeypatch).apply(ZONE, Change(None, new))
    assert json.loads(fake.sent[-1].content) == {
        "type": "MX",
        "data": "mail.example.com.",
        "priority": 10,
        "name": "@",
    }
    with pytest.raises(PlatformError):
        await connect("digitalocean", answers({}), monkeypatch).records(ZONE)


def dnsimple_page(*rows: dict[str, Any]) -> dict[str, Any]:
    return {"data": list(rows), "pagination": {"total_pages": 1}}


async def test_dnsimple_leaves_its_own_records_alone_and_sends_the_apex_as_empty(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    system = {"id": 1, "name": "", "type": "NS", "content": "ns1.", "ttl": 60, "priority": None}
    system["system_record"] = True
    before = Record("@", "NS", "ns1.", 60)
    for after in (Record("@", "NS", "ns2.", 60), None):
        dns = connect("dnsimple", answers(dnsimple_page(system)), monkeypatch)
        with pytest.raises(DnsRefused, match="keeps that record itself"):
            await dns.apply(ZONE, Change(before, after))
    fake = answers(dnsimple_page(), {})
    new = Record("@", "MX", "mail.example.com", priority=10)
    await connect("dnsimple", fake, monkeypatch).apply(ZONE, Change(None, new))
    body = json.loads(fake.sent[-1].content)
    assert (body["name"], body["priority"]) == ("", 10)
    with pytest.raises(PlatformError):
        await connect("dnsimple", answers({}), monkeypatch).records(ZONE)


async def test_porkbun_keeps_the_ttl_and_priority_and_refuses_a_failure(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    mx = {"id": "1", "name": ZONE, "type": "MX", "content": "mail.", "ttl": "600", "prio": "5"}
    fake = answers({"status": "SUCCESS", "records": [mx]}, {"status": "SUCCESS"})
    change = Change(Record("@", "MX", "mail.", 600, 5), Record("@", "MX", "mail2.", None, 5))
    await connect("porkbun", fake, monkeypatch).apply(ZONE, change)
    assert json.loads(fake.sent[-1].content) == {
        "name": "",
        "type": "MX",
        "content": "mail2.",
        "prio": 5,
        "ttl": 600,
    }
    for answer in ({"status": "ERROR"}, {"status": "SUCCESS"}):
        with pytest.raises(PlatformError):
            await connect("porkbun", answers(answer), monkeypatch).records(ZONE)


# Platforms that write a whole set of one name and type.


def gandi_set(values: list[str], kind: str = "A") -> dict[str, Any]:
    return {"rrset_name": "www", "rrset_type": kind, "rrset_ttl": 300, "rrset_values": values}


async def test_a_new_set_is_created_and_the_last_value_removes_the_set(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fake = answers([], {}, [gandi_set(["192.0.2.1"])], "")
    dns = connect("gandi", fake, monkeypatch)
    await dns.apply(ZONE, Change(None, Record("www", "A", "192.0.2.1")))
    assert json.loads(fake.sent[1].content)["rrset_ttl"] == 3600
    await dns.apply(ZONE, Change(Record("www", "A", "192.0.2.1", 300), None))
    assert fake.sent[3].method == "DELETE"


@pytest.mark.parametrize(
    ("sets", "change", "reason"),
    [
        ([], Change(None, Record("@", "MX", "x.", priority=1)), "priority in the value"),
        (
            [gandi_set(["a"]), gandi_set(["b"])],
            Change(None, Record("www", "A", "c")),
            "several sets",
        ),
        (
            [gandi_set(["a", "b"])],
            Change(Record("www", "A", "a", 300), Record("www", "A", "b")),
            "already there",
        ),
    ],
)
async def test_a_set_platform_refuses_what_is_not_clear(
    sets: list[object], change: Change, reason: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    fake = answers(sets)
    with pytest.raises(DnsRefused, match=reason):
        await connect("gandi", fake, monkeypatch).apply(ZONE, change)
    assert all(r.method == "GET" for r in fake.sent)


@pytest.mark.parametrize("name", ["gandi", "desec", "powerdns", "hetzner", "azure_dns"])
async def test_an_odd_answer_is_an_error(name: str, monkeypatch: pytest.MonkeyPatch) -> None:
    odd = [{"odd": 1}] if name in ("gandi", "desec") else {"odd": 1}
    with pytest.raises(PlatformError, match="unexpected_answer"):
        await connect(name, answers(odd), monkeypatch).records(ZONE)


async def test_desec_creates_deletes_and_follows_pages_on_its_own_host(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    one = [{"subname": "", "type": "A", "ttl": 3600, "records": ["192.0.2.1"]}]
    fake = answers([], {}, one, "")
    dns = connect("desec", fake, monkeypatch)
    await dns.apply(ZONE, Change(None, Record("@", "A", "192.0.2.1")))
    assert json.loads(fake.sent[1].content)["subname"] == ""
    await dns.apply(ZONE, Change(Record("@", "A", "192.0.2.1", 3600), None))
    assert str(fake.sent[3].url).endswith("/rrsets/@/A/")
    following = '<https://desec.io/api/v1/domains/example.com/rrsets/?cursor=x>; rel="next"'
    pages = [httpx.Response(200, json=one, headers={"Link": following})]
    pages.append(httpx.Response(200, json=[]))
    paged = Fake(lambda _: pages.pop(0))
    assert len(await connect("desec", paged, monkeypatch).records(ZONE)) == 1
    assert len(paged.requests) == 2
    hostile = {"Link": '<https://evil.example/>; rel="next"'}
    away = Fake(lambda _: httpx.Response(200, json=[], headers=hostile))
    with pytest.raises(PlatformError):
        await connect("desec", away, monkeypatch).records(ZONE)
    assert len(away.requests) == 1


def pdns_zone(disabled: bool) -> dict[str, Any]:
    records = [{"content": "192.0.2.1", "disabled": disabled}]
    row = {"name": "www.example.com.", "type": "A", "ttl": 300, "records": records}
    return {"rrsets": [row, row | {"type": "TXT", "records": []}]}


async def test_powerdns_leaves_a_disabled_record_alone_and_deletes_an_empty_set(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    change = Change(Record("www", "A", "192.0.2.1", 300), None)
    with pytest.raises(DnsRefused, match="disabled"):
        await connect("powerdns", answers(pdns_zone(True)), monkeypatch).apply(ZONE, change)
    fake = answers(pdns_zone(False), "")
    await connect("powerdns", fake, monkeypatch).apply(ZONE, change)
    assert json.loads(fake.sent[-1].content) == {
        "rrsets": [{"name": "www.example.com.", "type": "A", "changetype": "DELETE"}]
    }


def hetzner_page(ttl: int | None, next_page: int | None = None) -> dict[str, Any]:
    records = [{"value": "192.0.2.1", "comment": "web"}]
    row = {"name": "www", "type": "A", "ttl": ttl, "records": records}
    return {"rrsets": [row], "meta": {"pagination": {"next_page": next_page}}}


async def test_hetzner_sends_comments_back_and_changes_the_ttl_apart(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    empty = {"rrsets": [], "meta": {"pagination": {"next_page": None}}}
    fake = answers(hetzner_page(None, 2), empty, {}, {})
    change = Change(None, Record("www", "A", "192.0.2.2", 600))
    await connect("hetzner", fake, monkeypatch).apply(ZONE, change)
    assert json.loads(fake.sent[2].content)["records"] == [
        {"value": "192.0.2.1", "comment": "web"},
        {"value": "192.0.2.2"},
    ]
    assert json.loads(fake.sent[3].content) == {"ttl": 600}
    created = answers(empty, {}, hetzner_page(300), {})
    dns = connect("hetzner", created, monkeypatch)
    await dns.apply(ZONE, ADD)
    assert json.loads(created.sent[1].content)["ttl"] == 3600
    await dns.apply(ZONE, Change(Record("www", "A", "192.0.2.1", 300), None))
    assert created.sent[3].method == "DELETE"


def google_sets(**extra: object) -> dict[str, Any]:
    row = {"name": "www.example.com.", "type": "A", "ttl": 300, "rrdatas": ["192.0.2.1"]}
    return row | extra


async def test_google_follows_pages_and_leaves_a_routed_set_alone(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    routed = google_sets(routingPolicy={})
    fake = answers({"rrsets": [], "nextPageToken": "t"}, {"rrsets": [routed]})
    with pytest.raises(DnsRefused, match="routing policy"):
        await connect("google_dns", fake, monkeypatch).apply(
            ZONE, Change(Record("www", "A", "192.0.2.1", 300), None)
        )
    assert str(fake.sent[1].url).endswith("rrsets?pageToken=t")
    with pytest.raises(PlatformError):
        await connect("google_dns", answers([]), monkeypatch).records(ZONE)


async def test_google_creates_and_deletes_a_set(monkeypatch: pytest.MonkeyPatch) -> None:
    fake = answers({"rrsets": []}, {}, {"rrsets": [google_sets()]}, {})
    dns = connect("google_dns", fake, monkeypatch)
    await dns.apply(ZONE, ADD)
    assert "deletions" not in json.loads(fake.sent[1].content)
    await dns.apply(ZONE, Change(Record("www", "A", "192.0.2.1", 300), None))
    assert json.loads(fake.sent[3].content) == {"deletions": [google_sets()]}


def azure_set(kind: str, field: str, value: object, **more: object) -> dict[str, Any]:
    return {
        "name": "www",
        "type": f"Microsoft.Network/dnszones/{kind}",
        "etag": "e1",
        "properties": {"TTL": 300, field: value, **more},
    }


V4 = [{"ipv4Address": "1"}, {"ipv4Address": "2"}]
V6 = [{"ipv6Address": "::1"}, {"ipv6Address": "::2"}]
MAIL = [{"preference": 1, "exchange": "a."}, {"preference": 2, "exchange": "b."}]
SERVERS = [{"nsdname": "a."}, {"nsdname": "b."}]
TEXTS = [{"value": ["a", "b"]}, {"value": ["c" * 255, "c" * 45]}]


@pytest.mark.parametrize(
    ("kind", "field", "stored", "new", "sent"),
    [
        ("A", "ARecords", V4[:1], "2", V4),
        ("AAAA", "AAAARecords", V6[:1], "::2", V6),
        ("MX", "MXRecords", MAIL[:1], "2 b.", MAIL),
        ("NS", "NSRecords", SERVERS[:1], "b.", SERVERS),
        ("TXT", "TXTRecords", TEXTS[:1], "c" * 300, TEXTS),
    ],
)
async def test_azure_sends_the_old_records_back_as_they_were(
    kind: str,
    field: str,
    stored: object,
    new: str,
    sent: object,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fake = answers({"value": [azure_set(kind, field, stored)]}, {})
    dns = connect("azure_dns", fake, monkeypatch)
    await dns.apply(ZONE, Change(None, Record("www", kind, new)))
    assert json.loads(fake.sent[1].content) == {"properties": {"TTL": 300, field: sent}}
    assert fake.sent[1].headers["If-Match"] == "e1"


async def test_azure_lists_a_cname_follows_its_own_pages_and_creates_and_deletes(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    following = "https://management.azure.com/next?page=2"
    cname = azure_set("CNAME", "CNAMERecord", {"cname": "a."})
    soa = azure_set("SOA", "SOARecord", {"host": "ns."})
    fake = answers({"value": [soa], "nextLink": following}, {"value": [cname]})
    assert await connect("azure_dns", fake, monkeypatch).records(ZONE) == [
        Record("www", "CNAME", "a.", 300)
    ]
    created = answers({"value": []}, {}, {"value": [cname]}, "")
    dns = connect("azure_dns", created, monkeypatch)
    await dns.apply(ZONE, Change(None, Record("x", "CNAME", "b.")))
    assert created.sent[1].headers["If-None-Match"] == "*"
    await dns.apply(ZONE, Change(Record("www", "CNAME", "a.", 300), None))
    assert created.sent[3].method == "DELETE"
    hostile = answers({"value": [], "nextLink": "https://evil.example/"})
    with pytest.raises(PlatformError):
        await connect("azure_dns", hostile, monkeypatch).records(ZONE)


@pytest.mark.parametrize(
    ("rows", "change", "reason"),
    [
        ([], Change(None, Record("x", "SRV", "v")), "SRV sets are not written"),
        ([], Change(None, Record("x", "MX", "mail.")), "priority and a name"),
        (
            [azure_set("CNAME", "CNAMERecord", {"cname": "a."})],
            Change(None, Record("www", "CNAME", "b.")),
            "holds one value",
        ),
        (
            [azure_set("A", "ARecords", [], targetResource={"id": "x"})],
            Change(None, Record("www", "A", "1")),
            "alias",
        ),
    ],
)
async def test_azure_refuses_what_it_cannot_write(
    rows: list[object], change: Change, reason: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    fake = answers({"value": rows})
    with pytest.raises(DnsRefused, match=reason):
        await connect("azure_dns", fake, monkeypatch).apply(ZONE, change)
    assert all(r.method == "GET" for r in fake.sent)


def route53_list(body: str, truncated: str = "false", extra: str = "") -> str:
    return (
        '<ListResourceRecordSetsResponse xmlns="https://route53.amazonaws.com/doc/2013-04-01/">'
        f"<ResourceRecordSets>{body}</ResourceRecordSets><IsTruncated>{truncated}</IsTruncated>"
        f"{extra}</ListResourceRecordSetsResponse>"
    )


ALIAS = (
    "<ResourceRecordSet><Name>\\052.example.com.</Name><Type>A</Type>"
    "<AliasTarget><DNSName>x.</DNSName></AliasTarget></ResourceRecordSet>"
)
PLAIN = (
    "<ResourceRecordSet><Name>www.example.com.</Name><Type>A</Type><TTL>300</TTL>"
    "<ResourceRecords><ResourceRecord><Value>192.0.2.1</Value></ResourceRecord></ResourceRecords>"
    "</ResourceRecordSet>"
)


async def test_route53_follows_pages_and_leaves_an_alias_alone(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    more = "<NextRecordName>www.example.com.</NextRecordName><NextRecordType>A</NextRecordType>"
    fake = answers(route53_list(ALIAS, "true", more), route53_list(PLAIN))
    with pytest.raises(DnsRefused, match="alias or routed"):
        await connect("route53", fake, monkeypatch).apply(
            ZONE, Change(None, Record("*", "A", "192.0.2.9"))
        )
    assert "name=www.example.com.&type=A" in str(fake.sent[1].url)
    for answer in ("<html>", "<a/>"):
        with pytest.raises(PlatformError):
            await connect("route53", answers(answer), monkeypatch).records(ZONE)


async def test_route53_creates_and_deletes_with_a_session_token(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fake = answers(route53_list(""), "", route53_list(PLAIN), "")
    use_settings(monkeypatch, load_sample("dns", "route53"))
    monkeypatch.setenv("ROUTE53_SESSION_TOKEN", "test-session")
    dns = platform("dns", "route53").connect(httpx.AsyncClient(transport=httpx.MockTransport(fake)))
    await dns.apply(ZONE, ADD)
    assert fake.sent[1].content.count(b"<Change>") == 1
    assert fake.sent[1].headers["x-amz-security-token"] == "test-session"
    await dns.apply(ZONE, Change(Record("www", "A", "192.0.2.1", 300), None))
    assert b"<Action>DELETE</Action>" in fake.sent[3].content
    assert b"CREATE" not in fake.sent[3].content
