"""Route 53 on our DNS server, every operation over HTTP to the database: hosted zones (made, read,
listed, counted, commented, tagged and deleted), record sets and change batches (create, upsert and
delete, all or nothing), listing of record sets, GetChange, and every refusal of the service. The
calls are signed as the SDK signs them (us-east-1). The DNS server itself has its own tests."""

from collections.abc import AsyncIterator, Iterator
from xml.etree import ElementTree

import httpx
import pytest
from fastapi import FastAPI

from app.cloud.network import amazon_dns, proxy, settings_amazon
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
    proxy.apply(proxy.Config())


@pytest.fixture
async def aws(cloud: FastAPI) -> AsyncIterator[Aws]:
    """This file's client: a key that may use every network name."""
    async for signer in open_aws(cloud):
        yield signer


async def xml(aws: Aws, method: str, path: str, body: bytes = b"") -> httpx.Response:
    return await aws.send(method, path, body, XML, "route53")


def parse(response: httpx.Response) -> ElementTree.Element:
    root = ElementTree.fromstring(response.content)
    for node in root.iter():
        node.tag = node.tag.split("}")[-1]
    return root


def code_of(response: httpx.Response) -> str:
    return parse(response).findtext(".//Code") or ""


def zone_xml(name: str, reference: str, extra: str = "") -> bytes:
    return (
        f"<CreateHostedZoneRequest {NS}><Name>{name}</Name>"
        f"<CallerReference>{reference}</CallerReference>{extra}</CreateHostedZoneRequest>"
    ).encode()


def change(action: str, name: str, kind: str, value: str, ttl: str | None = "300") -> str:
    ttl_xml = f"<TTL>{ttl}</TTL>" if ttl is not None else ""
    return (
        f"<Change><Action>{action}</Action><ResourceRecordSet><Name>{name}</Name>"
        f"<Type>{kind}</Type>{ttl_xml}<ResourceRecords><ResourceRecord>"
        f"<Value>{value}</Value></ResourceRecord></ResourceRecords>"
        "</ResourceRecordSet></Change>"
    )


def batch(*changes: str, comment: str = "test") -> bytes:
    inner = "".join(changes)
    return (
        f"<ChangeResourceRecordSetsRequest {NS}><ChangeBatch>"
        f"<Comment>{comment}</Comment><Changes>{inner}</Changes>"
        f"</ChangeBatch></ChangeResourceRecordSetsRequest>"
    ).encode()


async def make_zone(aws: Aws, name: str = "shop.example.test", reference: str = "ref-1") -> str:
    made = await xml(aws, "POST", "/2013-04-01/hostedzone", zone_xml(name, reference))
    assert made.status_code == 201
    return (parse(made).findtext(".//HostedZone/Id") or "").rsplit("/", 1)[-1]


async def send_batch(aws: Aws, zone: str, *changes: str) -> httpx.Response:
    return await xml(aws, "POST", f"/2013-04-01/hostedzone/{zone}/rrset", batch(*changes))


async def record_sets(aws: Aws, zone: str, query: str = "") -> list[tuple[str, str, str]]:
    listed = parse(await xml(aws, "GET", f"/2013-04-01/hostedzone/{zone}/rrset{query}"))
    return [
        (rset.findtext("Name") or "", rset.findtext("Type") or "", rset.findtext("TTL") or "")
        for rset in listed.findall(".//ResourceRecordSets/ResourceRecordSet")
    ]


async def test_a_zone_is_made_read_listed_counted_and_commented(aws: Aws, on: None) -> None:
    zone = await make_zone(aws)
    got = parse(await xml(aws, "GET", f"/2013-04-01/hostedzone/{zone}"))
    assert got.findtext(".//Name") == "shop.example.test."
    assert got.findtext(".//ResourceRecordSetCount") == "2"
    assert len(got.findall(".//NameServers/NameServer")) == 2
    listed = parse(await xml(aws, "GET", "/2013-04-01/hostedzone"))
    assert len(listed.findall(".//HostedZones/HostedZone")) == 1
    counted = parse(await xml(aws, "GET", "/2013-04-01/hostedzonecount"))
    assert counted.findtext(".//HostedZoneCount") == "1"
    by_name = parse(
        await xml(aws, "GET", "/2013-04-01/hostedzonesbyname?dnsname=shop.example.test")
    )
    assert len(by_name.findall(".//HostedZones/HostedZone")) == 1
    commented = await xml(
        aws,
        "POST",
        f"/2013-04-01/hostedzone/{zone}",
        (
            f"<UpdateHostedZoneCommentRequest {NS}><Comment>shop zone</Comment>"
            "</UpdateHostedZoneCommentRequest>"
        ).encode(),
    )
    assert commented.status_code == 200
    assert parse(commented).findtext(".//Comment") == "shop zone"


async def test_a_zone_that_is_refused_or_missing_says_why(aws: Aws, on: None) -> None:
    await make_zone(aws, "shop.example.test", "ref-1")
    again = await xml(
        aws, "POST", "/2013-04-01/hostedzone", zone_xml("other.example.test", "ref-1")
    )
    assert again.status_code == 409
    assert code_of(again) == "HostedZoneAlreadyExists"
    private = await xml(
        aws,
        "POST",
        "/2013-04-01/hostedzone",
        zone_xml(
            "p.example.test",
            "ref-2",
            "<HostedZoneConfig><PrivateZone>true</PrivateZone></HostedZoneConfig>",
        ),
    )
    assert code_of(private) == "UnsupportedOperation"
    vpc = await xml(
        aws,
        "POST",
        "/2013-04-01/hostedzone",
        zone_xml("v.example.test", "ref-3", "<VPC><VPCId>vpc-1</VPCId></VPC>"),
    )
    assert code_of(vpc) == "UnsupportedOperation"
    bad_name = await xml(aws, "POST", "/2013-04-01/hostedzone", zone_xml("bad_name!", "ref-4"))
    assert code_of(bad_name) == "InvalidDomainName"
    no_name = await xml(
        aws,
        "POST",
        "/2013-04-01/hostedzone",
        f"<CreateHostedZoneRequest {NS}><CallerReference>r</CallerReference>"
        "</CreateHostedZoneRequest>".encode(),
    )
    assert code_of(no_name) == "ValidationError"
    assert code_of(await xml(aws, "GET", "/2013-04-01/hostedzone/ZNOTHERE1")) == "NoSuchHostedZone"
    assert code_of(await xml(aws, "GET", "/2013-04-01/hostedzone/bad-id")) == "InvalidInput"
    assert (
        code_of(await xml(aws, "GET", "/2013-04-01/hostedzone?marker=x"))
        == "InvalidPaginationToken"
    )
    assert code_of(await xml(aws, "PUT", "/2013-04-01/hostedzone/ZNOTHERE1")) == "InvalidAction"


async def test_a_zone_the_key_may_not_use_stays_hidden(aws: Aws, limited: Aws, on: None) -> None:
    zone = await make_zone(aws)
    denied = await xml(
        limited, "POST", "/2013-04-01/hostedzone", zone_xml("mine.example.test", "ref-9")
    )
    assert denied.status_code == 403
    assert code_of(denied) == "AccessDenied"
    assert (
        code_of(await xml(limited, "GET", f"/2013-04-01/hostedzone/{zone}")) == "NoSuchHostedZone"
    )


async def test_a_record_is_created_changed_and_deleted_all_or_nothing(aws: Aws, on: None) -> None:
    zone = await make_zone(aws)
    made = await send_batch(
        aws, zone, change("CREATE", "www.shop.example.test", "A", "203.0.113.10")
    )
    assert made.status_code == 200
    info = parse(made).findtext(".//ChangeInfo/Status")
    assert info == "INSYNC"
    assert ("www.shop.example.test.", "A", "300") in await record_sets(aws, zone)
    again = await send_batch(
        aws, zone, change("CREATE", "www.shop.example.test", "A", "203.0.113.10")
    )
    assert code_of(again) == "InvalidChangeBatch"
    upserted = await send_batch(
        aws, zone, change("UPSERT", "www.shop.example.test", "A", "203.0.113.11", "600")
    )
    assert upserted.status_code == 200
    assert ("www.shop.example.test.", "A", "600") in await record_sets(aws, zone)
    wrong_ttl = await send_batch(
        aws, zone, change("DELETE", "www.shop.example.test", "A", "203.0.113.11", "300")
    )
    assert code_of(wrong_ttl) == "InvalidChangeBatch"
    deleted = await send_batch(
        aws, zone, change("DELETE", "www.shop.example.test", "A", "203.0.113.11", "600")
    )
    assert deleted.status_code == 200
    assert ("www.shop.example.test.", "A", "600") not in await record_sets(aws, zone)
    gone = await send_batch(
        aws, zone, change("DELETE", "www.shop.example.test", "A", "203.0.113.11", "600")
    )
    assert code_of(gone) == "InvalidChangeBatch"


async def test_a_batch_with_one_bad_change_changes_nothing(aws: Aws, on: None) -> None:
    zone = await make_zone(aws)
    refused = await send_batch(
        aws,
        zone,
        change("CREATE", "ok.shop.example.test", "A", "203.0.113.20"),
        change("CREATE", "bad.shop.example.test", "A", "999.1.1.1"),
    )
    assert code_of(refused) == "InvalidChangeBatch"
    assert not [name for name, _, _ in await record_sets(aws, zone) if name.startswith("ok.")]


@pytest.mark.parametrize(
    ("changes", "expected"),
    [
        ((change("CREATE", "x.other.example.net", "A", "203.0.113.1"),), "InvalidChangeBatch"),
        (
            (change("CREATE", "x.shop.example.test", "A", "203.0.113.1", None),),
            "InvalidChangeBatch",
        ),
        ((change("CREATE", "x.shop.example.test", "A", "999.1.1.1"),), "InvalidChangeBatch"),
        ((change("CREATE", "x.shop.example.test", "AAAA", "not-ipv6"),), "InvalidChangeBatch"),
        ((change("CREATE", "x.shop.example.test", "TXT", "unquoted"),), "InvalidChangeBatch"),
        (
            (change("CREATE", "x.shop.example.test", "MX", "ten mail.example"),),
            "InvalidChangeBatch",
        ),
        ((change("UPSERT", "shop.example.test", "NS", "ns-9.example."),), "InvalidChangeBatch"),
        ((change("UPSERT", "shop.example.test", "SOA", "x"),), "UnsupportedOperation"),
        ((change("BOGUS", "x.shop.example.test", "A", "203.0.113.1"),), "InvalidChangeBatch"),
        ((change("CREATE", "x.shop.example.test", "DS", "1 2 3 4"),), "UnsupportedOperation"),
        (
            (
                change("CREATE", "x.shop.example.test", "A", "203.0.113.1").replace(
                    "<ResourceRecordSet>", "<ResourceRecordSet><Weight>5</Weight>"
                ),
            ),
            "UnsupportedOperation",
        ),
        (
            (
                change("CREATE", "x.shop.example.test", "A", "203.0.113.1").replace(
                    "<ResourceRecordSet>", "<ResourceRecordSet><AliasTarget>t</AliasTarget>"
                ),
            ),
            "UnsupportedOperation",
        ),
        ((), "InvalidChangeBatch"),
    ],
)
async def test_a_change_that_is_refused_says_why(
    aws: Aws,
    on: None,
    changes: tuple[str, ...],
    expected: str,
) -> None:
    zone = await make_zone(aws)
    assert code_of(await send_batch(aws, zone, *changes)) == expected


async def test_a_name_cannot_share_a_cname_with_another_type(aws: Aws, on: None) -> None:
    zone = await make_zone(aws)
    await send_batch(aws, zone, change("CREATE", "api.shop.example.test", "A", "203.0.113.30"))
    clash = await send_batch(
        aws, zone, change("CREATE", "api.shop.example.test", "CNAME", "www.example.net.")
    )
    assert code_of(clash) == "InvalidChangeBatch"


async def test_record_sets_are_listed_in_pages_and_refused_filters_are_named(
    aws: Aws, on: None
) -> None:
    zone = await make_zone(aws)
    await send_batch(aws, zone, change("CREATE", "a.shop.example.test", "A", "203.0.113.40"))
    listed = await record_sets(aws, zone)
    assert len(listed) == 3
    first = parse(await xml(aws, "GET", f"/2013-04-01/hostedzone/{zone}/rrset?maxitems=1"))
    assert first.findtext(".//IsTruncated") == "true"
    assert first.findtext(".//NextRecordType")
    assert (
        code_of(await xml(aws, "GET", f"/2013-04-01/hostedzone/{zone}/rrset?maxitems=0"))
        == "InvalidInput"
    )
    assert (
        code_of(await xml(aws, "GET", f"/2013-04-01/hostedzone/{zone}/rrset?identifier=x"))
        == "UnsupportedOperation"
    )


async def test_a_change_is_answered_by_its_id(aws: Aws, on: None) -> None:
    zone = await make_zone(aws)
    made = await send_batch(aws, zone, change("CREATE", "c.shop.example.test", "A", "203.0.113.50"))
    change_id = (parse(made).findtext(".//ChangeInfo/Id") or "").rsplit("/", 1)[-1]
    answer = parse(await xml(aws, "GET", f"/2013-04-01/change/{change_id}"))
    assert answer.findtext(".//Status") == "INSYNC"
    assert code_of(await xml(aws, "GET", "/2013-04-01/change/CNOTHERE1")) == "NoSuchChange"


async def test_zone_tags_are_added_listed_removed_and_capped(aws: Aws, on: None) -> None:
    zone = await make_zone(aws)
    tags = f"/2013-04-01/tags/hostedzone/{zone}"
    added = (
        f"<ChangeTagsForResourceRequest {NS}><AddTags><Tag><Key>env</Key><Value>dev</Value>"
        "</Tag></AddTags></ChangeTagsForResourceRequest>"
    ).encode()
    assert (await xml(aws, "POST", tags, added)).status_code == 200
    listed = parse(await xml(aws, "GET", tags))
    assert listed.findtext(".//ResourceTagSet/Tags/Tag/Key") == "env"
    removed = (
        f"<ChangeTagsForResourceRequest {NS}><RemoveTagKeys><Key>env</Key></RemoveTagKeys>"
        "</ChangeTagsForResourceRequest>"
    ).encode()
    assert (await xml(aws, "POST", tags, removed)).status_code == 200
    assert parse(await xml(aws, "GET", tags)).findall(".//ResourceTagSet/Tags/Tag") == []
    many = "".join(f"<Tag><Key>k{n}</Key><Value>v</Value></Tag>" for n in range(11))
    too_many = (
        f"<ChangeTagsForResourceRequest {NS}><AddTags>{many}</AddTags>"
        "</ChangeTagsForResourceRequest>"
    ).encode()
    assert code_of(await xml(aws, "POST", tags, too_many)) == "TooManyTags"
    assert (
        code_of(await xml(aws, "GET", f"/2013-04-01/tags/healthcheck/{zone}"))
        == "UnsupportedOperation"
    )


async def test_a_zone_with_only_its_own_records_is_deleted(aws: Aws, on: None) -> None:
    zone = await make_zone(aws)
    await send_batch(aws, zone, change("CREATE", "d.shop.example.test", "A", "203.0.113.60"))
    full = await xml(aws, "DELETE", f"/2013-04-01/hostedzone/{zone}")
    assert code_of(full) == "HostedZoneNotEmpty"
    await send_batch(aws, zone, change("DELETE", "d.shop.example.test", "A", "203.0.113.60"))
    deleted = await xml(aws, "DELETE", f"/2013-04-01/hostedzone/{zone}")
    assert deleted.status_code == 200
    assert parse(deleted).findtext(".//ChangeInfo/Status") == "INSYNC"
    assert code_of(await xml(aws, "GET", f"/2013-04-01/hostedzone/{zone}")) == "NoSuchHostedZone"


@pytest.mark.parametrize("template", sorted(amazon_dns.REFUSED_PREFIXES))
async def test_every_refused_route53_part_says_why(aws: Aws, on: None, template: str) -> None:
    path = "/2013-04-01" + template.replace("{id}", "ZEXAMPLE1").replace("{change}", "CEXAMPLE1")
    refused = await xml(aws, "GET", path)
    assert refused.status_code == 400
    assert code_of(refused) == "UnsupportedOperation"


async def test_a_zone_body_that_is_not_a_request_is_refused(aws: Aws, on: None) -> None:
    text_only = f"<CreateHostedZoneRequest {NS}>shop</CreateHostedZoneRequest>".encode()
    refused = await xml(aws, "POST", "/2013-04-01/hostedzone", text_only)
    assert code_of(refused) == "InvalidInput"


async def test_zones_are_listed_by_name_or_all_when_no_name_is_given(aws: Aws, on: None) -> None:
    await make_zone(aws, "shop.example.test", "ref-1")
    await make_zone(aws, "blog.example.test", "ref-2")
    listed = parse(await xml(aws, "GET", "/2013-04-01/hostedzonesbyname"))
    names = [zone.findtext("Name") for zone in listed.findall(".//HostedZones/HostedZone")]
    assert names == ["blog.example.test.", "shop.example.test."]


async def test_tags_are_served_for_hosted_zones_only(aws: Aws, on: None) -> None:
    zone = await make_zone(aws)
    added = (
        f"<ChangeTagsForResourceRequest {NS}><AddTags><Tag><Key>env</Key><Value>dev</Value>"
        "</Tag></AddTags></ChangeTagsForResourceRequest>"
    ).encode()
    refused = await xml(aws, "POST", f"/2013-04-01/tags/healthcheck/{zone}", added)
    assert code_of(refused) == "UnsupportedOperation"


async def test_a_change_with_a_bad_ttl_or_no_values_to_delete_is_refused(
    aws: Aws, on: None
) -> None:
    zone = await make_zone(aws)
    bad_ttl = change("CREATE", "t.shop.example.test", "A", "203.0.113.50", ttl="soon")
    assert code_of(await send_batch(aws, zone, bad_ttl)) == "InvalidChangeBatch"
    no_values = (
        "<Change><Action>DELETE</Action><ResourceRecordSet><Name>t.shop.example.test</Name>"
        "<Type>A</Type><TTL>300</TTL></ResourceRecordSet></Change>"
    )
    assert code_of(await send_batch(aws, zone, no_values)) == "InvalidChangeBatch"


async def test_a_batch_that_is_not_a_batch_or_a_change_without_a_set_is_refused(
    aws: Aws, on: None
) -> None:
    zone = await make_zone(aws)
    text_batch = (
        f"<ChangeResourceRecordSetsRequest {NS}><ChangeBatch>text</ChangeBatch>"
        "</ChangeResourceRecordSetsRequest>"
    ).encode()
    path = f"/2013-04-01/hostedzone/{zone}/rrset"
    assert code_of(await xml(aws, "POST", path, text_batch)) == "InvalidChangeBatch"
    no_set = "<Change><Action>CREATE</Action></Change>"
    assert code_of(await send_batch(aws, zone, no_set)) == "InvalidChangeBatch"


async def test_record_sets_can_start_at_a_name(aws: Aws, on: None) -> None:
    zone = await make_zone(aws)
    await send_batch(
        aws,
        zone,
        change("CREATE", "a.shop.example.test", "A", "203.0.113.40"),
        change("CREATE", "z.shop.example.test", "A", "203.0.113.41"),
    )
    later = await record_sets(aws, zone, "?startrecordname=m.shop.example.test")
    assert [name for name, _, _ in later] == ["z.shop.example.test."]
