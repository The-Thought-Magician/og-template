"""DNS zones, as Oracle's calls shape them, and the zones our own DNS server answers for.

A zone is a public (GLOBAL) primary zone of this machine. Its apex NS and SOA are written by the
zone itself, from the host suffix of the settings, and a client cannot write them. Views, secondary
zones, external masters and downstreams, DNSSEC, zone files and the zone transfer servers are not
built, and a call that sends them is refused. The records are in oracle_records.py.

`zones(session)` is one of the sources of dns_server.SOURCES: it gives the server every zone of
the rows, so a change in the database is answered after the server's next refresh."""

from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from starlette.responses import Response

from app.cloud.call import Refused
from app.cloud.network import google_dns_data as rdata
from app.cloud.network import oracle_common as common
from app.cloud.network.dns_server import TYPE_SOA, Zone
from app.cloud.network.settings_oracle import oracle_network_settings
from app.cloud.network.tables_oracle import NetworkOracleRecord, NetworkOracleZone
from app.cloud.topics.oracle_shape import (
    Req,
    conflict,
    invalid,
    new_id,
    not_found,
    refuse_sorting,
    reply,
    stamp,
    tags_of,
    text_of,
)

SWITCH = ("oracle_network_dns_enabled", "ORACLE_NETWORK_DNS_ENABLED")
TTL_SOA = 21600
TYPE_NS = 2
ZONE_OPTIONS = ("externalMasters", "externalDownstreams", "viewId")
ZONE_OPTIONS_SENTENCE = "Views, external masters and downstreams"
Doc = dict[str, Any]


def _nameserver() -> str:
    return f"dns1.{oracle_network_settings().oracle_network_host_suffix}."


def fqdn(text: str) -> str:
    """A name as our DNS server keeps it: lower case, with its dot. A name sent without its dot gets
    one, as Oracle accepts both; a bad label is a 400."""
    dotted = text if text.endswith(".") else f"{text}."
    try:
        return rdata.fqdn(dotted)
    except Refused as refused:
        raise invalid(refused.message) from None


def zone_name(text: object) -> str:
    if not isinstance(text, str) or not common.DOMAIN_NAME.fullmatch(text.strip()):
        raise invalid("The name of a zone must be a domain name.")
    return fqdn(text.strip().rstrip("."))


def _zone_doc(req: Req, body: Doc, zone_id: str, name: str, compartment: str) -> Doc:
    common.refuse_fields(body, ZONE_OPTIONS, ZONE_OPTIONS_SENTENCE)
    zone_type = text_of(body, "zoneType") or "PRIMARY"
    if zone_type != "PRIMARY":
        raise common.not_built("Secondary zones")
    scope = text_of(body, "scope") or "GLOBAL"
    if scope != "GLOBAL":
        raise common.not_built("Private zones, which need views")
    freeform, defined = tags_of(body)
    now = stamp(req.now)
    return {
        "id": zone_id,
        "name": name.rstrip("."),
        "zoneType": "PRIMARY",
        "scope": "GLOBAL",
        "viewId": None,
        "compartmentId": compartment,
        "serial": 1,
        "version": "1",
        "nameservers": [{"rdata": _nameserver()}],
        "resolutionMode": "MANAGED",
        "dnssecState": "DISABLED",
        "externalMasters": [],
        "externalDownstreams": [],
        "zoneTransferServers": [],
        "isProtected": False,
        "timeCreated": now,
        "lifecycleState": "ACTIVE",
        "freeformTags": freeform,
        "definedTags": defined,
        "systemTags": {},
    }


async def _zone_by_key(session: AsyncSession, tenancy: str, key: str, lock: bool, who: Any) -> Any:
    query = select(NetworkOracleZone).where(NetworkOracleZone.tenancy == tenancy)
    if key.startswith("ocid1."):
        query = query.where(NetworkOracleZone.id == key)
    else:
        query = query.where(NetworkOracleZone.name == fqdn(key))
    if lock:
        query = query.with_for_update()
    row = (await session.execute(query)).scalar_one_or_none()
    if row is None or not common.may(who, row.name):
        raise not_found()
    return row


async def zone_of(req: Req, *, lock: bool = False) -> Any:
    return await _zone_by_key(req.session, req.scope, req.args["zoneNameOrId"], lock, req.who)


def _view_of(row: Any) -> Doc:
    doc = dict(row.doc)
    doc["serial"] = row.serial
    return doc


async def create_zone(req: Req) -> Response:
    common.switched_on(*SWITCH)
    body = req.body
    name = zone_name(body.get("name"))
    common.refuse_outside(req.who, name)
    compartment = text_of(body, "compartmentId", required=True) or ""
    existing = await req.session.execute(
        select(NetworkOracleZone.id).where(NetworkOracleZone.name == name)
    )
    if existing.first() is not None:
        raise conflict("A zone with this name already exists.")
    zone_id = new_id("dnszone")
    doc = _zone_doc(req, body, zone_id, name, compartment)
    req.session.add(NetworkOracleZone(id=zone_id, tenancy=req.scope, name=name, serial=1, doc=doc))
    await req.session.flush()
    return reply(req, 201, doc)


async def get_zone(req: Req) -> Response:
    common.switched_on(*SWITCH)
    return reply(req, 200, _view_of(await zone_of(req)))


async def list_zones(req: Req) -> Response:
    common.switched_on(*SWITCH)
    refuse_sorting(req)
    rows = await req.session.execute(
        select(NetworkOracleZone).where(NetworkOracleZone.tenancy == req.scope)
    )
    found = [
        row
        for row in rows.scalars()
        if common.may(req.who, row.name) and _zone_matches(req, row.doc)
    ]
    shown, headers = common.page_of(req, found, lambda row: row.id)
    return reply(req, 200, [_view_of(row) for row in shown], headers)


def _zone_matches(req: Req, doc: Doc) -> bool:
    """The filters of a list of zones: name, compartment and scope, when the call sends them."""
    if "name" in req.query and doc["name"] != req.query["name"].rstrip(".").lower():
        return False
    if "compartmentId" in req.query and doc["compartmentId"] != req.query["compartmentId"]:
        return False
    return "scope" not in req.query or doc["scope"] == req.query["scope"]


async def update_zone(req: Req) -> Response:
    common.switched_on(*SWITCH)
    row = await zone_of(req, lock=True)
    body = req.body
    common.refuse_fields(body, ZONE_OPTIONS, ZONE_OPTIONS_SENTENCE)
    if body.get("resolutionMode") not in (None, "MANAGED"):
        raise common.not_built("Resolution modes other than MANAGED")
    if body.get("dnssecState") not in (None, "DISABLED"):
        raise common.not_built("DNSSEC")
    doc = dict(row.doc)
    if "freeformTags" in body or "definedTags" in body:
        doc["freeformTags"], doc["definedTags"] = tags_of(body)
    row.doc = doc
    return reply(req, 200, _view_of(row))


async def delete_zone(req: Req) -> Response:
    common.switched_on(*SWITCH)
    row = await zone_of(req, lock=True)
    records = await req.session.execute(
        select(NetworkOracleRecord).where(NetworkOracleRecord.zone_id == row.id)
    )
    for record in records.scalars():
        await req.session.delete(record)
    await req.session.delete(row)
    return reply(req, 204)


async def change_zone_compartment(req: Req) -> Response:
    common.switched_on(*SWITCH)
    row = await zone_of(req, lock=True)
    doc = dict(row.doc)
    doc["compartmentId"] = text_of(req.body, "compartmentId", required=True)
    row.doc = doc
    return reply(req, 204)


async def zone_content(req: Req) -> Response:
    common.switched_on(*SWITCH)
    raise common.not_built("Zone file export")


async def zone_from_file(req: Req) -> Response:
    common.switched_on(*SWITCH)
    raise common.not_built("Creating a zone from a zone file")


async def zones(session: AsyncSession) -> list[Zone]:
    """The zones of the rows, as the DNS server reads them: its apex NS and SOA, then the records
    of each zone. The rows are read in full, so the server never sees half a change."""
    found: list[Zone] = []
    servers = [_nameserver()]
    rows = await session.execute(select(NetworkOracleZone))
    for row in rows.scalars():
        zone = Zone(name=row.name, serial=int(row.serial), nameservers=servers)
        zone.rrsets[(row.name, TYPE_NS)] = (TTL_SOA, servers)
        soa = f"{servers[0]} hostmaster.{row.name} {row.serial} 21600 3600 259200 300"
        zone.rrsets[(row.name, TYPE_SOA)] = (TTL_SOA, [soa])
        records = await session.execute(
            select(NetworkOracleRecord).where(NetworkOracleRecord.zone_id == row.id)
        )
        for record in records.scalars():
            code = rdata.CODES[record.rtype]
            zone.rrsets[(record.domain, code)] = (record.ttl, list(record.rdata))
        found.append(zone)
    return found
