"""Route 53 on our DNS server: hosted zones, record sets and their change batches, tags, and the
refusals. The calls are signed as the SDK signs them (us-east-1). The zones are handed to the DNS
server's source, which is checked here; the DNS server itself is tested with its own file."""

import re
from collections.abc import AsyncIterator, Callable, Iterator

import pytest
from fastapi import FastAPI

from app.cloud.call import Refused
from app.cloud.network import (
    amazon_dns,
    amazon_dns_changes,
    amazon_dns_names,
    amazon_dns_xml,
    settings_amazon,
)
from app.cloud.network.settings_amazon import NetworkSettings

from .conftest import Aws
from .network_support import open_aws

XML = {"content-type": "text/xml"}
NS = 'xmlns="https://route53.amazonaws.com/doc/2013-04-01/"'


@pytest.fixture
def on(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    monkeypatch.setattr(
        settings_amazon,
        "network_settings",
        lambda: NetworkSettings(
            network_gateways_enabled=False,
            network_balancers_enabled=False,
            network_dns_enabled=True,
            network_certificates_enabled=False,
        ),
    )
    yield


@pytest.fixture
async def aws(cloud: FastAPI) -> AsyncIterator[Aws]:
    """This file's client: a key that may use every network name."""
    async for signer in open_aws(cloud):
        yield signer


def zone_xml(name: str, reference: str) -> bytes:
    return (
        f"<CreateHostedZoneRequest {NS}><Name>{name}</Name>"
        f"<CallerReference>{reference}</CallerReference></CreateHostedZoneRequest>"
    ).encode()


def batch(*changes: str, comment: str = "test") -> bytes:
    inner = "".join(changes)
    return (
        f"<ChangeResourceRecordSetsRequest {NS}><ChangeBatch>"
        f"<Comment>{comment}</Comment><Changes>{inner}</Changes>"
        f"</ChangeBatch></ChangeResourceRecordSetsRequest>"
    ).encode()


def change(action: str, name: str, kind: str, value: str, ttl: int = 300) -> str:
    return (
        f"<Change><Action>{action}</Action><ResourceRecordSet><Name>{name}</Name>"
        f"<Type>{kind}</Type><TTL>{ttl}</TTL><ResourceRecords><ResourceRecord>"
        f"<Value>{value}</Value></ResourceRecord></ResourceRecords>"
        f"</ResourceRecordSet></Change>"
    )


def code_of(text: str) -> str:
    found = re.search(r"<Code>([^<]+)</Code>", text)
    assert found is not None
    return found.group(1)


async def zone_of(aws: Aws, name: str, reference: str) -> str:
    made = await aws.send(
        "POST", "/2013-04-01/hostedzone", zone_xml(name, reference), XML, "route53"
    )
    assert made.status_code == 201
    found = re.search(r"<Id>/hostedzone/([A-Z0-9]+)</Id>", made.text)
    assert found is not None
    return found.group(1)


async def test_zone_is_made_with_its_name_servers_and_a_change(aws: Aws, on: None) -> None:
    zone = await zone_of(aws, "example.test", "ref-1")
    got = await aws.send("GET", f"/2013-04-01/hostedzone/{zone}", b"", {}, "route53")
    assert got.status_code == 200
    assert "<Name>example.test.</Name>" in got.text
    assert "ns-1.local." in got.text


async def test_record_batches_are_all_or_nothing(aws: Aws, on: None) -> None:
    zone = await zone_of(aws, "batch.test", "ref-2")
    path = f"/2013-04-01/hostedzone/{zone}/rrset/"
    one = change("CREATE", "www.batch.test", "A", "192.0.2.10")
    assert (await aws.send("POST", path, batch(one), XML, "route53")).status_code == 200
    again = await aws.send("POST", path, batch(one), XML, "route53")
    assert code_of(again.text) == "InvalidChangeBatch"
    bad_type = change("UPSERT", "www.batch.test", "A", "not-an-ip")
    refused = await aws.send(
        "POST",
        path,
        batch(change("UPSERT", "x.batch.test", "A", "192.0.2.11"), bad_type),
        XML,
        "route53",
    )
    assert code_of(refused.text) == "InvalidChangeBatch"
    listed = await aws.send("GET", path.rstrip("/"), b"", {}, "route53")
    assert "x.batch.test." not in listed.text


async def test_a_cname_cannot_share_a_name_and_an_alias_is_refused(aws: Aws, on: None) -> None:
    zone = await zone_of(aws, "cname.test", "ref-3")
    path = f"/2013-04-01/hostedzone/{zone}/rrset/"
    await aws.send(
        "POST", path, batch(change("CREATE", "a.cname.test", "A", "192.0.2.1")), XML, "route53"
    )
    clash = await aws.send(
        "POST",
        path,
        batch(change("CREATE", "a.cname.test", "CNAME", "b.cname.test.")),
        XML,
        "route53",
    )
    assert code_of(clash.text) == "InvalidChangeBatch"
    alias = (
        "<Change><Action>CREATE</Action><ResourceRecordSet><Name>c.cname.test</Name>"
        "<Type>A</Type><AliasTarget><HostedZoneId>Z</HostedZoneId>"
        "<DNSName>x.</DNSName></AliasTarget></ResourceRecordSet></Change>"
    )
    refused = await aws.send("POST", path, batch(alias), XML, "route53")
    assert code_of(refused.text) == "UnsupportedOperation"


async def test_a_zone_with_records_is_not_deleted(aws: Aws, on: None) -> None:
    zone = await zone_of(aws, "full.test", "ref-4")
    await aws.send(
        "POST",
        f"/2013-04-01/hostedzone/{zone}/rrset/",
        batch(change("CREATE", "w.full.test", "A", "192.0.2.5")),
        XML,
        "route53",
    )
    gone = await aws.send("DELETE", f"/2013-04-01/hostedzone/{zone}", b"", {}, "route53")
    assert code_of(gone.text) == "HostedZoneNotEmpty"


async def test_the_dns_source_lists_the_zone_records(cloud: FastAPI, aws: Aws, on: None) -> None:
    zone = await zone_of(aws, "source.test", "ref-5")
    await aws.send(
        "POST",
        f"/2013-04-01/hostedzone/{zone}/rrset/",
        batch(change("CREATE", "h.source.test", "A", "192.0.2.7", 60)),
        XML,
        "route53",
    )
    async with cloud.state.sessions.begin() as session:
        found = await amazon_dns.route53_zones(session)
    entry = next(item for item in found if item.name == "source.test.")
    assert entry.rrsets[("h.source.test.", 1)] == (60, ["192.0.2.7"])
    assert entry.nameservers == ["ns-1.local.", "ns-2.local."]


async def test_a_private_zone_is_refused(aws: Aws, on: None) -> None:
    body = (
        f"<CreateHostedZoneRequest {NS}><Name>p.test</Name>"
        f"<CallerReference>ref-6</CallerReference><HostedZoneConfig>"
        f"<PrivateZone>true</PrivateZone></HostedZoneConfig></CreateHostedZoneRequest>"
    )
    refused = await aws.send("POST", "/2013-04-01/hostedzone", body.encode(), XML, "route53")
    assert refused.status_code == 400
    assert "Private zones" in refused.text


async def test_a_refused_part_of_route53_says_why(aws: Aws, on: None) -> None:
    refused = await aws.send("GET", "/2013-04-01/healthcheck", b"", {}, "route53")
    assert code_of(refused.text) == "UnsupportedOperation"
    assert "Health checks" in refused.text


def message_of(check: Callable[[], object]) -> str:
    with pytest.raises(Refused) as refused:
        check()
    return refused.value.message


@pytest.mark.parametrize(
    ("kind", "values", "message"),
    [
        ("A", [], "needs between 1 and 400 values"),
        ("A", ["203.0.113.1"] * 401, "needs between 1 and 400 values"),
        ("A", ["x" * 4001], "are too long"),
        ("CNAME", ["a.test.", "b.test."], "holds exactly one value"),
        ("TXT", ["unquoted"], "is a quoted string"),
        ("SPF", ['"'], "is a quoted string"),
        ("A", ["not-an-address"], "not an IPv4 address"),
        ("A", ["2001:db8::1"], "not an IPv4 address"),
        ("AAAA", ["203.0.113.1"], "not an IPv6 address"),
        ("MX", ["bad"], "not a valid MX value"),
        ("NS", [""], "cannot be empty"),
    ],
)
def test_record_values_must_fit_their_type(kind: str, values: list[str], message: str) -> None:
    assert message in message_of(lambda: amazon_dns_changes._check_values(kind, values))


def test_quoted_text_and_a_valid_address_are_accepted() -> None:
    amazon_dns_changes._check_values("TXT", ['"ok"'])
    amazon_dns_changes._check_values("A", ["203.0.113.1"])


def test_a_name_is_kept_with_its_dot_in_lower_case() -> None:
    assert amazon_dns_names.fqdn("Shop.Example.Test.") == "shop.example.test."
    assert amazon_dns_names.fqdn("Shop.Example.Test") == "shop.example.test."


def test_xml_with_a_document_type_or_broken_markup_is_refused() -> None:
    entity = b"<!DOCTYPE x [<!ENTITY e 'y'>]><a/>"
    assert message_of(lambda: amazon_dns_xml.read(entity)).startswith("The XML holds a document")
    assert message_of(lambda: amazon_dns_xml.read(b"<a>")) == (
        "The request body is not well-formed XML."
    )


def test_an_empty_xml_value_is_written_as_an_empty_element() -> None:
    assert amazon_dns_xml._el("Comment", None) == ""
