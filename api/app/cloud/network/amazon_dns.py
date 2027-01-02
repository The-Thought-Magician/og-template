"""Route 53 hosted zones, their records and their tags, with our own DNS server answering for them.

A public zone is made with its name servers and its start of authority as records, as Route 53
makes them. `route53_zones` gives those zones to dns_server, which answers for every zone of the
server (it is the Amazon source in dns_server.SOURCES). Private zones, health checks, traffic
policies, DNSSEC, alias records, weighted and failover sets are refused with their reasons.
Record sets and change batches are in amazon_dns_changes.py.
"""

from collections import defaultdict
from collections.abc import Awaitable, Callable
from typing import Any
from urllib.parse import parse_qs

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession
from starlette.responses import Response

from app.cloud.call import Call, Refused
from app.cloud.network import dns_server, google_dns_data, proxy
from app.cloud.network.amazon_common import (
    ALNUM_UPPER,
    Ask,
    clean_text,
    may_use,
    net,
    off,
    random_id,
    require,
    signed,
)
from app.cloud.network.amazon_dns_changes import HANDLERS as CHANGE_HANDLERS
from app.cloud.network.amazon_dns_changes import (
    change_info,
    new_change,
    record_sets_of,
)
from app.cloud.network.amazon_dns_names import fqdn, zone, zone_id_of
from app.cloud.network.amazon_dns_xml import items, read, reply, text
from app.cloud.network.tables_amazon import NetworkRecord, NetworkZone

OFF_DNS = "Route 53 is off on this server: set NETWORK_DNS_ENABLED=true to turn it on."
SERVICE = "route53"
Answer = tuple[str, int, dict[str, Any] | None, str | None]
Handler = Callable[[Ask], Awaitable[Answer]]
PREFIX = "/2013-04-01"
REFUSED_PREFIXES: dict[str, str] = {
    "/healthcheck": "Health checks are not served here: nothing is checked from outside.",
    "/keysigningkey": "DNSSEC is not served here.",
    "/hostedzone/{id}/enable-dnssec": "DNSSEC is not served here.",
    "/hostedzone/{id}/disable-dnssec": "DNSSEC is not served here.",
    "/hostedzone/{id}/dnssec": "DNSSEC is not served here.",
    "/trafficpolicy": "Traffic policies are not served here.",
    "/trafficpolicies": "Traffic policies are not served here.",
    "/trafficpolicyinstance": "Traffic policies are not served here.",
    "/trafficpolicyinstances": "Traffic policies are not served here.",
    "/queryloggingconfig": "Query logging is not served here.",
    "/cidrcollection": "CIDR collections are not served here.",
    "/delegationset": "Reusable delegation sets are not served here.",
    "/reusabledelegationsetlimit": "Reusable delegation sets are not served here.",
    "/geolocation": "Geolocation records are not served here.",
    "/hostedzone/{id}/associatevpc": "Private zones are not served here.",
    "/hostedzone/{id}/disassociatevpc": "Private zones are not served here.",
    "/hostedzone/{id}/authorizevpcassociation": "Private zones are not served here.",
    "/hostedzone/{id}/deauthorizevpcassociation": "Private zones are not served here.",
    "/hostedzonesbyvpc": "Private zones are not served here.",
    "/hostedzone/{id}/rrsetprotection": "Record set protection is not served here.",
    "/hostedzone/{id}/rrsetchanges": "Change lists are not served here: use GetChange.",
    "/hostedzone/{id}/changebatches": "Change lists are not served here: use GetChange.",
    "/hostedzone/{id}/changebatches/{change}": "Change lists are not served here: use GetChange.",
    "/hostedzone/{id}/tier": "Hosted zone tiers are not served here.",
    "/hostedzone/{id}/features": "Hosted zone features are not served here.",
    "/hostedzonelimit": "Zone limits are not served here.",
    "/checkeripranges": "Checker addresses are not served here: there are no health checks.",
    "/testdnsanswer": "Test answers are not served here: query the DNS server directly.",
}
TAG_TYPES = ("hostedzone",)


def nameservers(settings: Any) -> list[str]:
    suffix = settings.network_dns_suffix
    return [f"ns-1.{suffix}.", f"ns-2.{suffix}."]


async def _count(session: AsyncSession, zone_id: str) -> int:
    return int(
        await session.scalar(
            select(func.count()).select_from(NetworkRecord).where(NetworkRecord.zone_id == zone_id)
        )
        or 0
    )


def _zone_json(row: NetworkZone, count: int) -> dict[str, Any]:
    body: dict[str, Any] = {
        "Id": f"/hostedzone/{row.id}",
        "Name": row.name,
        "CallerReference": row.caller_reference,
        "Config": {"PrivateZone": False, **({"Comment": row.comment} if row.comment else {})},
        "ResourceRecordSetCount": count,
    }
    return body


def _delegation(servers: list[str]) -> dict[str, Any]:
    return {"NameServers": {"NameServer": servers}}


async def create_hosted_zone(ask: Ask) -> Answer:
    body = ask.params.get("CreateHostedZoneRequest", ask.params)
    if not isinstance(body, dict):
        raise Refused("InvalidInput", "The request body is not a CreateHostedZoneRequest.", 400)
    if text(body, "DelegationSetId") or items(body, "VPC"):
        raise off("Delegation sets and private zones are not served here.")
    config = body.get("HostedZoneConfig") or {}
    if text(config, "PrivateZone", "false") != "false":
        raise off("Private zones are not served here: a public zone is the only kind.")
    name = fqdn(text(body, "Name"), "Name")
    if not may_use(ask.caller, name):
        raise Refused("AccessDenied", "This key may not make a hosted zone with that name.", 403)
    reference = clean_text(text(body, "CallerReference"), "CallerReference", 128, low=1)
    if await ask.session.scalar(
        select(NetworkZone).where(NetworkZone.caller_reference == reference)
    ):
        raise Refused(
            "HostedZoneAlreadyExists", "A hosted zone with that caller reference exists.", 409
        )
    comment = text(config, "Comment")
    zone_id = "Z" + random_id(ALNUM_UPPER, 13)
    row = NetworkZone(
        id=zone_id,
        name=name,
        caller_reference=reference,
        comment=clean_text(comment, "Comment", 256) if comment else None,
        created_at=ask.now,
    )
    ask.session.add(row)
    servers = nameservers(net())
    soa = f"{servers[0]} hostmaster.{name} 1 7200 900 1209600 86400"
    for kind, ttl, values in (("NS", 172800, servers), ("SOA", 900, [soa])):
        ask.session.add(
            NetworkRecord(zone_id=zone_id, name=name, type=kind, ttl=ttl, values=values)
        )
    info = await new_change(ask.session, zone_id, None, ask.now)
    out = {
        "HostedZone": _zone_json(row, 2),
        "ChangeInfo": info,
        "DelegationSet": _delegation(servers),
    }
    return "CreateHostedZoneResponse", 201, out, f"/2013-04-01/hostedzone/{zone_id}"


async def get_hosted_zone(ask: Ask) -> Answer:
    row = await zone(ask, zone_id_of(ask.path["zone"]))
    count = await _count(ask.session, row.id)
    out = {"HostedZone": _zone_json(row, count), "DelegationSet": _delegation(nameservers(net()))}
    return "GetHostedZoneResponse", 200, out, None


async def _zones_sorted(ask: Ask) -> list[NetworkZone]:
    rows = (await ask.session.scalars(select(NetworkZone).order_by(NetworkZone.name))).all()
    return [row for row in rows if may_use(ask.caller, row.name)]


async def list_hosted_zones(ask: Ask) -> Answer:
    if "marker" in ask.query:
        raise Refused(
            "InvalidPaginationToken", "No marker is issued here: every zone is in one list.", 400
        )
    rows = await _zones_sorted(ask)
    items_out = [_zone_json(row, await _count(ask.session, row.id)) for row in rows]
    out = {"HostedZones": {"HostedZone": items_out}, "IsTruncated": False, "MaxItems": "100"}
    return "ListHostedZonesResponse", 200, out, None


async def list_hosted_zones_by_name(ask: Ask) -> Answer:
    rows = await _zones_sorted(ask)
    by_name = ask.query.get("dnsname")
    if by_name:
        rows = [row for row in rows if row.name >= fqdn(by_name, "dnsname")]
    zones = [_zone_json(r, await _count(ask.session, r.id)) for r in rows[:100]]
    out = {"HostedZones": {"HostedZone": zones}, "IsTruncated": len(rows) > 100, "MaxItems": "100"}
    return "ListHostedZonesByNameResponse", 200, out, None


async def hosted_zone_count(ask: Ask) -> Answer:
    total = len(await _zones_sorted(ask))
    return "GetHostedZoneCountResponse", 200, {"HostedZoneCount": total}, None


async def update_comment(ask: Ask) -> Answer:
    row = await zone(ask, zone_id_of(ask.path["zone"]), lock=True)
    comment = text(ask.params.get("UpdateHostedZoneCommentRequest", ask.params), "Comment")
    row.comment = clean_text(comment, "Comment", 256) if comment else None
    count = await _count(ask.session, row.id)
    return "UpdateHostedZoneCommentResponse", 200, {"HostedZone": _zone_json(row, count)}, None


async def delete_hosted_zone(ask: Ask) -> Answer:
    row = await zone(ask, zone_id_of(ask.path["zone"]), lock=True)
    extra = [
        r
        for r in await record_sets_of(ask.session, row.id)
        if not (r.name == row.name and r.type in ("NS", "SOA"))
    ]
    if extra:
        raise Refused(
            "HostedZoneNotEmpty", "The hosted zone contains record sets other than NS and SOA.", 400
        )
    for record in await record_sets_of(ask.session, row.id):
        await ask.session.delete(record)
    await ask.session.delete(row)
    info = await new_change(ask.session, row.id, None, ask.now)
    return "DeleteHostedZoneResponse", 200, {"ChangeInfo": info}, None


async def get_change_answer(ask: Ask) -> Answer:
    info = await change_info(ask.session, ask.caller, last_part(ask.path["change"]))
    return "GetChangeResponse", 200, {"ChangeInfo": info}, None


async def list_tags(ask: Ask) -> Answer:
    if ask.path["resource_type"] not in TAG_TYPES:
        raise off("Tags are served for hosted zones only.")
    row = await zone(ask, zone_id_of(ask.path["resource_id"]))
    tags = [{"Key": k, "Value": v} for k, v in dict(row.tags or {}).items()]
    out = {
        "ResourceTagSet": {
            "ResourceType": "hostedzone",
            "ResourceId": row.id,
            "Tags": {"Tag": tags},
        }
    }
    return "ListTagsForResourceResponse", 200, out, None


async def change_tags(ask: Ask) -> Answer:
    if ask.path["resource_type"] not in TAG_TYPES:
        raise off("Tags are served for hosted zones only.")
    row = await zone(ask, zone_id_of(ask.path["resource_id"]), lock=True)
    body = ask.params.get("ChangeTagsForResourceRequest", ask.params)
    tags = dict(row.tags or {})
    for item in items(body.get("AddTags") or {}, "Tag"):
        tags[clean_text(text(item, "Key"), "Key", 128, low=1)] = clean_text(
            text(item, "Value", ""), "Value", 256
        )
    for key in items(body.get("RemoveTagKeys") or {}, "Key"):
        tags.pop(str(key), None)
    if len(tags) > 10:
        raise Refused("TooManyTags", "A hosted zone holds at most 10 tags.", 400)
    row.tags = tags
    return "ChangeTagsForResourceResponse", 200, None, None


HANDLERS: dict[tuple[str, str], Handler] = {
    ("POST", "/2013-04-01/hostedzone"): create_hosted_zone,
    ("GET", "/2013-04-01/hostedzone"): list_hosted_zones,
    ("GET", "/2013-04-01/hostedzonesbyname"): list_hosted_zones_by_name,
    ("GET", "/2013-04-01/hostedzonecount"): hosted_zone_count,
    ("GET", "/2013-04-01/hostedzone/{zone}"): get_hosted_zone,
    ("POST", "/2013-04-01/hostedzone/{zone}"): update_comment,
    ("DELETE", "/2013-04-01/hostedzone/{zone}"): delete_hosted_zone,
    ("GET", "/2013-04-01/change/{change}"): get_change_answer,
    ("GET", "/2013-04-01/tags/{resource_type}/{resource_id}"): list_tags,
    ("POST", "/2013-04-01/tags/{resource_type}/{resource_id}"): change_tags,
}


def last_part(raw: str) -> str:
    return raw.rsplit("/", 1)[-1]


def _refusal(path: str) -> str | None:
    """The reason a path is not served, when it is one of the parts this server refuses."""
    for template, sentence in REFUSED_PREFIXES.items():
        full = PREFIX + template
        if proxy.match_template(full, path) is not None:
            return sentence
        if proxy.match_template(full + "/{rest+}", path) is not None:
            return sentence
    return None


def _route(method: str, path: str) -> tuple[Handler, dict[str, str]] | None:
    for (verb, template), handler in HANDLERS.items():
        if verb != method:
            continue
        found = proxy.match_template(template, path)
        if found is not None:
            return handler, found
    return None


async def answer(call: Call) -> Response:
    """A signed Route 53 call. Route 53 signs with us-east-1, whatever region the server has."""
    caller = await signed(call, SERVICE, region="us-east-1")
    require(net().network_dns_enabled, OFF_DNS)
    request = call.request
    path = request.raw_path.rstrip("/") or "/"
    sentence = _refusal(path)
    if sentence is not None:
        raise off(sentence)
    found = _route(request.method, path)
    if found is None:
        raise Refused("InvalidAction", "There is no such Route 53 operation.", 400)
    handler, path_values = found
    query = parse_qs(request.query, keep_blank_values=True)
    ask = Ask(
        call,
        caller,
        params=read(request.body),
        path=path_values,
        query={key: values[0] for key, values in query.items()},
        query_all=query,
    )
    name, status, out, location = await handler(ask)
    return reply(name, out or {}, status, location)


async def route53_zones(session: AsyncSession) -> list[dns_server.Zone]:
    """The zones of Route 53 for the DNS server: every record set of every zone, and the apex name
    servers. The serial is 1, as the start of authority is stored with the records."""
    zones = (await session.scalars(select(NetworkZone))).all()
    records = (await session.scalars(select(NetworkRecord))).all()
    by_zone: dict[str, list[NetworkRecord]] = defaultdict(list)
    for record in records:
        by_zone[record.zone_id].append(record)
    found: list[dns_server.Zone] = []
    for row in zones:
        zone_data = dns_server.Zone(name=row.name, serial=1, nameservers=[])
        for record in by_zone[row.id]:
            code = google_dns_data.CODES[record.type]
            zone_data.rrsets[(record.name, code)] = (record.ttl or 300, list(record.values))
            if record.type == "NS" and record.name == row.name:
                zone_data.nameservers = list(record.values)
        found.append(zone_data)
    return found


HANDLERS.update(CHANGE_HANDLERS)
