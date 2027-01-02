"""Azure DNS zones and record sets (`Microsoft.Network/dnsZones`, api-version 2018-05-01).

A zone and its record sets are rows. Our DNS server reads them through `zones_source`, which is
added to its SOURCES by the join. A new zone gets its start of authority and its name servers at
once, as Azure makes them, and every change to its records counts one more in the SOA serial.
Private zones need virtual networks, which this server does not run, so they are refused.
"""

import re
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession
from starlette.responses import Response

from app.cloud import auth
from app.cloud.call import Call, Refused
from app.cloud.network import azure_arm as arm
from app.cloud.network import azure_dns_values as values
from app.cloud.network import dns_server
from app.cloud.network.settings_amazon import network_settings
from app.cloud.network.settings_azure import azure_network_settings
from app.cloud.network.tables_azure import AzureRecordSet, AzureZone

VERSION = "2018-05-01"
KIND = "Microsoft.Network/dnsZones"
LABEL = re.compile(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?")
ZONE_NAME = "A zone name is a DNS name of at least two labels, up to 253 characters."
NO_PRIVATE = "Private zones need virtual networks, which this server does not run."
ZONE_TAKEN = "A zone with this name already exists on this server."
SOA_MISSING = "The SOA record set is made with its zone and cannot be created here."
SOA_REMOVE = "The SOA record set cannot be removed."
CNAME_CLASH = "A CNAME record set cannot sit beside other record sets at the same name."
CNAME_APEX = "A CNAME record set cannot sit at the zone apex."
ZONE_LIMIT = "This server already holds the most zones it may hold."
SET_LIMIT = "This zone already holds the most record sets it may hold."
SUFFIX_KEY = "$recordsetnamesuffix"
VNET_KEYS = ["registrationVirtualNetworks", "resolutionVirtualNetworks"]
# The type codes the DNS server answers with, as its own table has them.
CODES = {
    "A": 1,
    "NS": 2,
    "CNAME": 5,
    "SOA": 6,
    "PTR": 12,
    "MX": 15,
    "TXT": 16,
    "AAAA": 28,
    "SRV": 33,
    "CAA": 257,
}


async def run(call: Call, caller: auth.Caller, route: arm.Route, query: dict[str, str]) -> Response:
    """Answers one DNS call. The switch, the api-version and the scope are checked first."""
    arm.enabled("network_dns_enabled")
    arm.check_version(query, frozenset({VERSION}))
    arm.check_scope(route)
    if route.subscription is None or not route.rest or route.rest[0].lower() != "dnszones":
        raise arm.unknown_call()
    return await _dispatch(call, caller, route, route.rest[1:], query)


async def _dispatch(
    call: Call, caller: auth.Caller, route: arm.Route, rest: tuple[str, ...], query: dict[str, str]
) -> Response:
    method = call.request.method
    if not rest:
        if method != "GET":
            raise arm.unknown_call()
        return await _list_zones(call, caller, route, query)
    if len(rest) == 1:
        return await _zone(call, caller, route, rest[0], method)
    if len(rest) == 2 and method == "GET":
        kind = rest[1].lower()
        wanted = None if kind in ("all", "recordsets") else rest[1].upper()
        if wanted is not None and wanted not in values.TYPES:
            raise Refused("InvalidRequestContent", "The record type is not one Azure has.", 400)
        return await _list_sets(call, caller, route, rest[0], wanted, query)
    if len(rest) == 3:
        return await _set(call, caller, route, rest[0], rest[1].upper(), rest[2], method)
    raise arm.unknown_call()


def _zone_name(text: str) -> str:
    """A zone name in lower case, without the final dot, checked as a DNS name."""
    name = text.strip().lower().rstrip(".")
    labels = name.split(".")
    if len(name) > 253 or len(labels) < 2 or not all(LABEL.fullmatch(each) for each in labels):
        raise Refused("InvalidResourceName", ZONE_NAME, 400)
    return name


def _suffix() -> str:
    return network_settings().network_dns_suffix


def _dot(name: str) -> str:
    """A name with its final dot, as the DNS server keeps its names."""
    return name if name.endswith(".") else f"{name}."


async def _zone_row(session: AsyncSession, route: arm.Route, name: str) -> AzureZone:
    """The zone of a call, or the ARM not-found answer when it is not there or out of scope."""
    row = await session.get(AzureZone, _zone_name(name))
    if row is None or not arm.in_scope(row.subscription, row.resource_group, route):
        raise arm.not_found("zone")
    return row


async def _counts(session: AsyncSession, keys: list[str]) -> dict[str, int]:
    """Record sets per zone, for a list of zones."""
    query = select(AzureRecordSet.zone, func.count()).group_by(AzureRecordSet.zone)
    query = query.where(AzureRecordSet.zone.in_(keys))
    return {zone: count for zone, count in (await session.execute(query)).all()}


def _zone_body(call: Call, row: AzureZone, sets: int) -> dict[str, Any]:
    """A zone as Azure shows it, with the name servers and the limits of this server."""
    settings = azure_network_settings()
    suffix = _suffix()
    rid = arm.resource_id(row.subscription, row.resource_group, KIND, row.name)
    properties = {
        "zoneType": row.zone_type,
        "maxNumberOfRecordSets": settings.network_azure_record_set_limit,
        "maxNumberOfRecordsPerRecordSet": settings.network_azure_record_value_limit,
        "numberOfRecordSets": sets,
        "nameServers": [f"ns1.{suffix}.", f"ns2.{suffix}."],
        "registrationVirtualNetworks": [],
        "resolutionVirtualNetworks": [],
    }
    return arm.envelope(KIND, rid, row.name, row.location, row.etag, properties, row.tags)


async def _list_zones(
    call: Call, caller: auth.Caller, route: arm.Route, query: dict[str, str]
) -> Response:
    session = call.session
    sub, group = arm.list_scope(route)
    assert sub is not None, "run() checks the subscription before a list"
    stmt = select(AzureZone).order_by(AzureZone.key)
    stmt = stmt.where(func.lower(AzureZone.subscription) == sub)
    if group is not None:
        stmt = stmt.where(func.lower(AzureZone.resource_group) == group)
    found = (await session.scalars(stmt)).all()
    rows = [row for row in found if caller.may_use_network(row.name)]
    counts = await _counts(session, [row.key for row in rows])
    items = [_zone_body(call, row, counts.get(row.key, 0)) for row in rows]
    return arm.reply(call, arm.page(call, items, query))


async def _zone(
    call: Call, caller: auth.Caller, route: arm.Route, name: str, method: str
) -> Response:
    """The zone itself: create or update it, read it, change its tags or delete it."""
    if method == "PUT":
        return await _put_zone(call, caller, route, name)
    if method not in ("GET", "PATCH", "DELETE"):
        raise arm.unknown_call()
    row = await _zone_row(call.session, route, name)
    arm.may_use(caller, row.name)
    if method == "GET":
        counts = await _counts(call.session, [row.key])
        return arm.reply(call, _zone_body(call, row, counts.get(row.key, 0)))
    if method == "PATCH":
        return await _patch_zone(call, row)
    arm.condition(call.request.headers, row.etag)
    await call.session.delete(row)
    return arm.empty(call, 200)


async def _put_zone(call: Call, caller: auth.Caller, route: arm.Route, name: str) -> Response:
    session = call.session
    zone = _zone_name(name)
    if route.group is None:
        raise arm.unknown_call()
    arm.may_use(caller, zone)
    body = arm.body_of(call)
    props = arm.properties_of(body)
    if props.get("zoneType", "Public") != "Public":
        raise Refused("NotSupported", NO_PRIVATE, 400)
    arm.refuse_if_sent(props, VNET_KEYS, "Virtual networks")
    location = arm.check_location(body)
    row = await session.get(AzureZone, zone)
    if row is not None and not arm.in_scope(row.subscription, row.resource_group, route):
        raise Refused("Conflict", ZONE_TAKEN, 409)
    arm.condition(call.request.headers, row.etag if row is not None else None)
    if row is not None:
        row.tags = arm.tags_of(body)
        row.etag = arm.new_etag()
        counts = await _counts(session, [row.key])
        return arm.reply(call, _zone_body(call, row, counts.get(row.key, 0)), 200, row.etag)
    await _check_zone_room(session)
    row = _new_zone(route, zone, location, body)
    session.add(row)
    await session.flush()
    _add_apex_sets(session, row.key)
    counts = await _counts(session, [row.key])
    return arm.reply(call, _zone_body(call, row, counts.get(row.key, 0)), 201, row.etag)


async def _check_zone_room(session: AsyncSession) -> None:
    limit = azure_network_settings().network_azure_zone_limit
    count = await session.scalar(select(func.count()).select_from(AzureZone))
    if (count or 0) >= limit:
        raise Refused("QuotaExceeded", ZONE_LIMIT, 409)


def _new_zone(route: arm.Route, zone: str, location: str, body: dict[str, Any]) -> AzureZone:
    return AzureZone(
        key=zone,
        name=zone,
        subscription=route.subscription or "",
        resource_group=route.group or "",
        location=location,
        zone_type="Public",
        etag=arm.new_etag(),
        tags=arm.tags_of(body),
    )


def _add_apex_sets(session: AsyncSession, zone: str) -> None:
    """The start of authority and the name servers at the apex, as Azure makes them on create."""
    suffix = _suffix()
    soa = {
        "host": f"ns1.{suffix}.",
        "email": f"hostmaster.{suffix}.",
        "serialNumber": 1,
        "refreshTime": 3600,
        "retryTime": 600,
        "expireTime": 2419200,
        "minimumTTL": 300,
    }
    session.add(_set_row(zone, "@", "SOA", 3600, {"SOARecord": soa}, {}))
    nameservers = [{"nsdname": f"ns1.{suffix}."}, {"nsdname": f"ns2.{suffix}."}]
    session.add(_set_row(zone, "@", "NS", 172800, {"NSRecords": nameservers}, {}))


def _set_row(
    zone: str,
    relative: str,
    record_type: str,
    ttl: int,
    vals: dict[str, Any],
    metadata: dict[str, str],
) -> AzureRecordSet:
    return AzureRecordSet(
        zone=zone,
        relative=relative,
        record_type=record_type,
        ttl=ttl,
        values=vals,
        metadata_=metadata,
        etag=arm.new_etag(),
    )


async def _patch_zone(call: Call, row: AzureZone) -> Response:
    """Changes the tags only. The zone type and the virtual networks are set at create."""
    arm.condition(call.request.headers, row.etag)
    body = arm.body_of(call)
    props = arm.properties_of(body)
    # A PATCH that named another location or a virtual network would be ignored, so it is refused.
    arm.check_location(body)
    arm.refuse_if_sent(props, VNET_KEYS, "Virtual networks")
    if props.get("zoneType", row.zone_type) != row.zone_type:
        raise Refused("NotSupported", "The zone type cannot be changed after create.", 400)
    if "tags" in body:
        row.tags = arm.tags_of(body)
    row.etag = arm.new_etag()
    counts = await _counts(call.session, [row.key])
    return arm.reply(call, _zone_body(call, row, counts.get(row.key, 0)), 200, row.etag)


async def _set(
    call: Call,
    caller: auth.Caller,
    route: arm.Route,
    zone_name: str,
    record_type: str,
    relative_text: str,
    method: str,
) -> Response:
    """One record set: create, update, read or delete it."""
    session = call.session
    zone = await _zone_row(session, route, zone_name)
    arm.may_use(caller, zone.name)
    if record_type not in values.TYPES:
        raise Refused("InvalidRequestContent", "The record type is not one Azure has.", 400)
    relative = values.relative_name(relative_text)
    row = await session.get(AzureRecordSet, (zone.key, relative, record_type))
    match method:
        case "GET":
            if row is None:
                raise arm.not_found("record set")
            return arm.reply(call, _set_body(call, zone, row))
        case "DELETE":
            return await _delete_set(call, row)
        case "PUT" | "PATCH":
            return await _write_set(call, zone, relative, record_type, row, method == "PATCH")
    raise arm.unknown_call()


async def _delete_set(call: Call, row: AzureRecordSet | None) -> Response:
    if row is None:
        return arm.empty(call, 204)
    if row.record_type == "SOA":
        raise Refused("NotSupported", SOA_REMOVE, 400)
    arm.condition(call.request.headers, row.etag)
    await call.session.delete(row)
    await _bump(call.session, row.zone)
    return arm.empty(call, 200)


async def _bump(session: AsyncSession, zone: str) -> None:
    """Counts one more change in the zone's SOA serial, so that resolvers see the change."""
    soa = await session.get(AzureRecordSet, (zone, "@", "SOA"))
    assert soa is not None, "a zone is made with its SOA, which is never deleted alone"
    record = dict(soa.values.get("SOARecord") or {})
    record["serialNumber"] = (int(record.get("serialNumber", 0)) + 1) % 2**32
    soa.values = dict(soa.values) | {"SOARecord": record}
    soa.etag = arm.new_etag()


async def _write_set(
    call: Call,
    zone: AzureZone,
    relative: str,
    record_type: str,
    row: AzureRecordSet | None,
    patch: bool,
) -> Response:
    """Create or change a record set. A PATCH keeps what it does not send."""
    session = call.session
    body = arm.body_of(call)
    props = arm.properties_of(body)
    if row is None and record_type == "SOA":
        raise Refused("NotSupported", SOA_MISSING, 400)
    arm.condition(call.request.headers, row.etag if row is not None else None)
    values.check_only_type(record_type, props)
    await _check_cname(session, zone.key, relative, record_type)
    # A PATCH keeps the time to live, the metadata and the values it does not send.
    kept = row if patch else None
    ttl = kept.ttl if kept is not None and "TTL" not in props else values.ttl_of(props)
    metadata = (
        kept.metadata_
        if kept is not None and "metadata" not in props
        else values.metadata_of(props)
    )
    if kept is not None and values.PROPERTY[record_type] not in props:
        vals = kept.values
    else:
        vals = values.values_of(record_type, props)
    if row is None:
        await _check_set_room(session, zone.key)
        row = _set_row(zone.key, relative, record_type, ttl, vals, metadata)
        session.add(row)
        status = 201
    else:
        row.ttl, row.values, row.metadata_ = ttl, vals, metadata
        row.etag = arm.new_etag()
        status = 200
    await session.flush()
    await _bump(session, zone.key)
    return arm.reply(call, _set_body(call, zone, row), status, row.etag)


async def _check_cname(session: AsyncSession, zone: str, relative: str, record_type: str) -> None:
    """A CNAME name holds no other record set, and the apex holds no CNAME."""
    if record_type == "CNAME" and relative == "@":
        raise Refused("NotSupported", CNAME_APEX, 400)
    others = select(AzureRecordSet.record_type).where(
        AzureRecordSet.zone == zone, AzureRecordSet.relative == relative
    )
    kinds = set((await session.scalars(others)).all())
    if record_type == "CNAME" and kinds - {"CNAME"}:
        raise Refused("Conflict", CNAME_CLASH, 409)
    if record_type != "CNAME" and "CNAME" in kinds:
        raise Refused("Conflict", CNAME_CLASH, 409)


async def _check_set_room(session: AsyncSession, zone: str) -> None:
    limit = azure_network_settings().network_azure_record_set_limit
    count = await session.scalar(
        select(func.count()).select_from(AzureRecordSet).where(AzureRecordSet.zone == zone)
    )
    if (count or 0) >= limit:
        raise Refused("QuotaExceeded", SET_LIMIT, 409)


def _set_body(call: Call, zone: AzureZone, row: AzureRecordSet) -> dict[str, Any]:
    """A record set as Azure shows it: its name, its type, its time to live and its values."""
    rid = arm.resource_id(zone.subscription, zone.resource_group, KIND, zone.name)
    set_id = f"{rid}/{row.record_type}/{row.relative}"
    fqdn = f"{zone.name}." if row.relative == "@" else f"{row.relative}.{zone.name}."
    properties = {
        "TTL": row.ttl,
        "metadata": dict(row.metadata_ or {}),
        "fqdn": fqdn,
        "provisioningState": "Succeeded",
    } | dict(row.values or {})
    return {
        "id": set_id,
        "name": row.relative,
        "type": f"{KIND}/{row.record_type}",
        "etag": row.etag,
        "properties": properties,
    }


async def _list_sets(
    call: Call,
    caller: auth.Caller,
    route: arm.Route,
    zone_name: str,
    record_type: str | None,
    query: dict[str, str],
) -> Response:
    """The record sets of a zone, of all types or of one, with the name suffix filter Azure has."""
    session = call.session
    zone = await _zone_row(session, route, zone_name)
    arm.may_use(caller, zone.name)
    stmt = select(AzureRecordSet).where(AzureRecordSet.zone == zone.key)
    if record_type is not None:
        stmt = stmt.where(AzureRecordSet.record_type == record_type)
    rows = list((await session.scalars(stmt.order_by(AzureRecordSet.relative))).all())
    suffix = query.get(SUFFIX_KEY)
    if suffix:
        rows = [row for row in rows if row.relative.endswith(suffix.lower())]
    items = [_set_body(call, zone, row) for row in rows]
    return arm.reply(call, arm.page(call, items, query))


def _texts_of(row: AzureRecordSet) -> list[str]:
    """One record set as the DNS server's text, one string per value, for its type."""
    vals = row.values or {}
    match row.record_type:
        case "A":
            return [str(each["ipv4Address"]) for each in vals.get("ARecords", [])]
        case "AAAA":
            return [str(each["ipv6Address"]) for each in vals.get("AAAARecords", [])]
        case "CNAME":
            return [_dot(str(vals["CNAMERecord"]["cname"]))]
        case "NS":
            return [_dot(str(each["nsdname"])) for each in vals.get("NSRecords", [])]
        case "PTR":
            return [_dot(str(each["ptrdname"])) for each in vals.get("PTRRecords", [])]
        case "MX":
            return [f"{each['preference']} {_dot(each['exchange'])}" for each in vals["MXRecords"]]
        case "SRV":
            return [
                f"{each['priority']} {each['weight']} {each['port']} {_dot(each['target'])}"
                for each in vals.get("SRVRecords", [])
            ]
        case "TXT":
            return [" ".join(f'"{text}"' for text in each["value"]) for each in vals["TXTRecords"]]
        case "CAA":
            caa = vals["caaRecords"]
            return [f'{each["flags"]} {each["tag"]} "{each["value"]}"' for each in caa]
        case _:  # SOA, the one type left.
            soa = vals["SOARecord"]
            host, email = _dot(soa["host"]), _dot(soa["email"])
            return [
                f"{host} {email} {soa['serialNumber']} {soa['refreshTime']} "
                f"{soa['retryTime']} {soa['expireTime']} {soa['minimumTTL']}"
            ]


async def zones_source(session: AsyncSession) -> list[dns_server.Zone]:
    """The Azure zones as our DNS server answers them, for its SOURCES. The apex SOA and NS are
    the zone's own record sets, so they are answered as the others are."""
    suffix = _suffix()
    zones = (await session.scalars(select(AzureZone))).all()
    sets = (await session.scalars(select(AzureRecordSet))).all()
    by_zone: dict[str, list[AzureRecordSet]] = {}
    for row in sets:
        by_zone.setdefault(row.zone, []).append(row)
    found: list[dns_server.Zone] = []
    for zone in zones:
        apex = _dot(zone.key)
        rows = by_zone.get(zone.key, [])
        serial = 1
        for row in rows:
            if row.record_type == "SOA":
                serial = int((row.values or {}).get("SOARecord", {}).get("serialNumber", 1))
        out = dns_server.Zone(
            name=apex, serial=serial, nameservers=[f"ns1.{suffix}.", f"ns2.{suffix}."]
        )
        for row in rows:
            name = apex if row.relative == "@" else f"{row.relative}.{apex}"
            out.rrsets[(name, CODES[row.record_type])] = (row.ttl, _texts_of(row))
        found.append(out)
    return found
