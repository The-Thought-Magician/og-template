"""Cloud DNS calls (`/dns/v1/projects/...`): managed zones, record sets, changes and operations.

A zone is a resource; its record sets are rows of their own, which the DNS server reads. A change
is applied as one batch in one transaction: the zone's row is locked first, then every deletion is
checked against what is there, then every addition, then the whole zone is checked again. The
apex NS and SOA records are made by the zone, and cannot be changed by a client."""

from typing import Any, NamedTuple

from sqlalchemy import and_, delete, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.cloud.auth import Caller
from app.cloud.call import Call
from app.cloud.network import google_dns_data as rdata
from app.cloud.network import google_ops
from app.cloud.network import google_path as paths
from app.cloud.network import google_store as store
from app.cloud.network import google_values as values
from app.cloud.network.google_dns_ops import (
    op_cancel,
    op_delete,
    op_get,
    op_list,
    zone_op_list,
)
from app.cloud.network.google_path import Route
from app.cloud.network.settings_google import google_network_settings
from app.cloud.network.tables_google import NetworkGoogleRecord, NetworkGoogleResource

SERVICE = "dns"
ZONES = "managedZones"
KNOWN_ZONE = {
    "name", "dnsName", "description", "visibility", "labels", "kind", "id", "creationTime",
    "nameServers", "nameServerSet", "cloudLoggingConfig", "privateVisibilityConfig",
    "reverseLookupConfig", "peeringConfig", "dnssecConfig", "forwardingConfig",
    "serviceDirectoryConfig",
}  # fmt: skip
REFUSED_ZONE = ("dnssecConfig", "forwardingConfig", "peeringConfig", "serviceDirectoryConfig")
REFUSED_ZONE_TEXT = "DNSSEC, forwarding, peering and Service Directory need Google's network."
TTL_MAX = 2147483647
Key = tuple[str, str]


class Rec(NamedTuple):
    name: str
    type: str
    ttl: int
    rrdatas: list[str]


def _zone_dns(row: NetworkGoogleResource) -> str:
    return str(row.body["dnsName"])


def _out(rec: Rec) -> dict[str, Any]:
    return {"kind": "dns#resourceRecordSet", "name": rec.name, "type": rec.type,
            "ttl": rec.ttl, "rrdatas": rec.rrdatas}  # fmt: skip


def _apex(zone: NetworkGoogleResource) -> list[Rec]:
    """The NS and SOA records the zone makes for itself. The serial is the zone's version."""
    dns = _zone_dns(zone)
    servers = zone.body.get("nameServers", [])
    soa = f"{servers[0]} hostmaster.{dns} {zone.version} 21600 3600 259200 300"
    return [Rec(dns, "NS", 21600, list(servers)), Rec(dns, "SOA", 21600, [soa])]


def _zone_out(row: NetworkGoogleResource) -> dict[str, Any]:
    return dict(row.body)


def _record(entry: Any, dns: str) -> Rec:
    if not isinstance(entry, dict):
        raise values.invalid("A record set must be a JSON object.")
    name = rdata.fqdn(str(entry.get("name", "")))
    rtype = str(entry.get("type", "")).upper()
    ttl = entry.get("ttl", 300)
    if isinstance(ttl, bool) or not isinstance(ttl, int) or not 0 <= ttl <= TTL_MAX:
        raise values.invalid("The ttl must be a whole number of seconds.")
    rrdatas = entry.get("rrdatas")
    if not isinstance(rrdatas, list) or not all(isinstance(item, str) for item in rrdatas):
        raise values.invalid("rrdatas must be a list of strings.")
    if name != dns and not name.endswith("." + dns):
        raise values.invalid(f"The record name {name} is outside the zone {dns}.")
    if name == dns and rtype in ("NS", "SOA"):
        raise values.precondition("The NS and SOA records of the zone are set by the zone itself.")
    return Rec(name, rtype, ttl, rdata.check(rtype, rrdatas))


def _same(row: NetworkGoogleRecord, rec: Rec) -> bool:
    return row.ttl == rec.ttl and sorted(row.rrdatas) == sorted(rec.rrdatas)


async def _records(
    session: AsyncSession, project: str, zone: str
) -> dict[Key, NetworkGoogleRecord]:
    query = select(NetworkGoogleRecord).where(
        NetworkGoogleRecord.project == project, NetworkGoogleRecord.zone == zone
    )  # fmt: skip
    rows = (await session.execute(query)).scalars()
    return {(row.name, row.type): row for row in rows}


async def _apply(
    session: AsyncSession,
    project: str,
    zone: NetworkGoogleResource,
    adds: list[Rec],
    dels: list[Rec],
) -> None:
    """One batch: deletions first, then additions, then the rules a zone must keep."""
    dns = _zone_dns(zone)
    current = await _records(session, project, zone.name)
    for rec in dels:
        row = current.pop((rec.name, rec.type), None)
        if row is None or not _same(row, rec):
            raise values.precondition(
                f"The record set {rec.name} {rec.type} to delete is not there as written."
            )
        await session.delete(row)
    await session.flush()
    for rec in adds:
        if (rec.name, rec.type) in current:
            raise values.exists("record set", f"{rec.name} {rec.type}")
        row = NetworkGoogleRecord(project=project, zone=zone.name, name=rec.name,
                                  type=rec.type, ttl=rec.ttl, rrdatas=rec.rrdatas)  # fmt: skip
        session.add(row)
        current[(rec.name, rec.type)] = row
    if len(current) > google_network_settings().google_network_max_rrsets_per_zone:
        raise values.precondition("The zone has too many record sets on this machine.")
    _check_cnames(dns, current)
    await session.flush()


def _check_cnames(dns: str, current: dict[Key, NetworkGoogleRecord]) -> None:
    """A CNAME cannot sit with other records of its name, as Cloud DNS does not allow it."""
    types: dict[str, set[str]] = {}
    for name, rtype in current:
        types.setdefault(name, set()).add(rtype)
    for name, kinds in types.items():
        if "CNAME" in kinds and len(kinds) > 1:
            raise values.precondition(f"A CNAME record cannot sit with others at {name}.")
        if "CNAME" in kinds and name == dns:
            raise values.precondition("A CNAME record cannot sit at the zone apex.")


async def _zone(
    call: Call, project: str, name: str, *, lock: bool = False
) -> NetworkGoogleResource:
    return await store.must(call.session, SERVICE, project, ZONES, name, "managed zone", lock=lock)


async def _dns_name_taken(session: AsyncSession, dns: str) -> bool:
    return any(
        row.body.get("dnsName") == dns for row in await store.everything(session, SERVICE, ZONES)
    )


def _labels(body: dict[str, Any]) -> dict[str, str]:
    labels = body.get("labels", {})
    if not isinstance(labels, dict) or len(labels) > 64:
        raise values.invalid("labels must be an object of at most 64 entries.")
    return {str(key): str(value) for key, value in labels.items()}


def _refuse_zone(body: dict[str, Any]) -> None:
    for key in REFUSED_ZONE:
        if body.get(key):
            raise values.not_built(REFUSED_ZONE_TEXT)
    private = body.get("privateVisibilityConfig") or {}
    if private.get("networks") or private.get("gkeClusters"):
        raise values.not_built(
            "Private zones bound to networks need Google's VPC, not this machine."
        )
    if (body.get("cloudLoggingConfig") or {}).get("enableLogging"):
        raise values.not_built("Cloud Logging for DNS queries is not run here.")
    unknown = set(body) - KNOWN_ZONE
    if unknown:
        raise values.invalid(f"Unknown field {sorted(unknown)[0]} of a managed zone.")


async def project_get(call: Call, caller: Caller, route: Route) -> dict[str, Any]:
    return {"kind": "dns#project", "id": route.names[0]}


async def zone_create(call: Call, caller: Caller, route: Route) -> dict[str, Any]:
    project = route.names[0]
    # fmt: skip
    body = values.json_body(
        call.request.body, google_network_settings().google_network_max_document_bytes
    )
    name = str(body.get("name", ""))
    values.check_name(name, "managed zone")
    values.check_prefix(caller.network_prefix, name)
    _refuse_zone(body)
    dns = rdata.fqdn(str(body.get("dnsName", "")))
    visibility = body.get("visibility", "public")
    if visibility not in ("public", "private"):
        raise values.invalid("visibility must be public or private.")
    if await _dns_name_taken(call.session, dns):
        raise values.precondition("Another zone on this machine already serves that name.")
    servers = [google_network_settings().google_network_name_server]
    zone = {
        "kind": "dns#managedZone", "id": values.new_id(), "name": name, "dnsName": dns,
        "description": str(body.get("description", "")), "visibility": visibility,
        "labels": _labels(body), "creationTime": values.stamp(call.now), "nameServers": servers,
    }  # fmt: skip
    # fmt: skip
    await store.create(
        call.session, SERVICE, project, ZONES, name, zone, call.now, kind="managed zone"
    )
    return zone


async def zone_list(call: Call, caller: Caller, route: Route) -> dict[str, Any]:
    query = paths.params(call.request.query)
    project = route.names[0]
    dns_filter = query.get("dnsName")
    rows, more = await store.page(
        call.session, SERVICE, project, ZONES, after=values.page_token_in(query.get("pageToken")),
        limit=values.page_size(query.get("maxResults")),
        keep=lambda row: values.allowed(caller.network_prefix, row.name)
        and (dns_filter is None or row.body.get("dnsName") == dns_filter),
    )  # fmt: skip
    out: dict[str, Any] = {"kind": "dns#managedZonesListResponse",
                           "managedZones": [_zone_out(row) for row in rows]}  # fmt: skip
    if more is not None:
        out["nextPageToken"] = values.page_token_out(more)
    return out


async def zone_get(call: Call, caller: Caller, route: Route) -> dict[str, Any]:
    project, name = route.names
    values.check_prefix(caller.network_prefix, name)
    return _zone_out(await _zone(call, project, name))


async def _zone_change(call: Call, caller: Caller, route: Route, replace: bool) -> dict[str, Any]:
    project, name = route.names
    values.check_prefix(caller.network_prefix, name)
    # fmt: skip
    body = values.json_body(
        call.request.body, google_network_settings().google_network_max_document_bytes
    )
    _refuse_zone(body)
    zone = await _zone(call, project, name, lock=True)
    if "visibility" in body and body["visibility"] != zone.body.get("visibility"):
        raise values.not_built("The visibility of a zone cannot change after it is made.")
    new = dict(zone.body)
    if replace:
        new["description"] = str(body.get("description", ""))
        new["labels"] = _labels(body)
    else:
        if "description" in body:
            new["description"] = str(body["description"])
        if "labels" in body:
            new["labels"] = _labels(body)
    await store.save(call.session, zone, new, call.now)
    op = google_ops.dns_op(name, "update", new, call.now)
    await _op_save(call, project, name, op)
    return op


async def zone_patch(call: Call, caller: Caller, route: Route) -> dict[str, Any]:
    return await _zone_change(call, caller, route, replace=False)


async def zone_update(call: Call, caller: Caller, route: Route) -> dict[str, Any]:
    return await _zone_change(call, caller, route, replace=True)


async def zone_delete(call: Call, caller: Caller, route: Route) -> dict[str, Any]:
    project, name = route.names
    values.check_prefix(caller.network_prefix, name)
    zone = await _zone(call, project, name, lock=True)
    if await _records(call.session, project, name):
        raise values.precondition(
            "The zone still has record sets other than its NS and SOA records."
        )
    children = NetworkGoogleResource.parent == name
    await call.session.execute(delete(NetworkGoogleResource).where(
        NetworkGoogleResource.service == SERVICE, NetworkGoogleResource.project == project,
        NetworkGoogleResource.collection.in_(["changes", "operations"]), children,
    ))  # fmt: skip
    await store.remove(call.session, zone)
    return {}


async def _op_save(call: Call, project: str, zone: str, op: dict[str, Any]) -> None:
    await store.create(
        call.session, SERVICE, project, "operations", op["id"], op, call.now,
        kind="operation", location="global", parent=zone,
    )  # fmt: skip


async def _next_change(session: AsyncSession, project: str, zone: str) -> int:
    query = select(func.count()).select_from(NetworkGoogleResource).where(
        NetworkGoogleResource.service == SERVICE,
        NetworkGoogleResource.project == project,
        NetworkGoogleResource.collection == "changes",
        NetworkGoogleResource.parent == zone,
    )  # fmt: skip
    return int((await session.execute(query)).scalar_one()) + 1


async def change_create(call: Call, caller: Caller, route: Route) -> dict[str, Any]:
    project, name = route.names
    values.check_prefix(caller.network_prefix, name)
    # fmt: skip
    body = values.json_body(
        call.request.body, google_network_settings().google_network_max_document_bytes
    )
    additions, deletions = body.get("additions", []), body.get("deletions", [])
    if not isinstance(additions, list) or not isinstance(deletions, list):
        raise values.invalid("additions and deletions must be lists.")
    if not additions and not deletions:
        raise values.invalid("A change must add or delete at least one record set.")
    zone = await _zone(call, project, name, lock=True)
    dns = _zone_dns(zone)
    adds = [_record(entry, dns) for entry in additions]
    dels = [_record(entry, dns) for entry in deletions]
    await _apply(call.session, project, zone, adds, dels)
    seq = await _next_change(call.session, project, name)
    change = {
        "kind": "dns#change", "id": str(seq), "startTime": values.stamp(call.now),
        "status": "done", "isServing": True,
        "additions": [_out(rec) for rec in adds], "deletions": [_out(rec) for rec in dels],
    }  # fmt: skip
    await store.create(
        call.session, SERVICE, project, "changes", f"{seq:010d}", change, call.now,
        kind="change", location="global", parent=name,
    )  # fmt: skip
    return change


async def change_list(call: Call, caller: Caller, route: Route) -> dict[str, Any]:
    project, name = route.names
    values.check_prefix(caller.network_prefix, name)
    await _zone(call, project, name)
    query = paths.params(call.request.query)
    rows, more = await store.page(
        call.session, SERVICE, project, "changes", parent=name,
        after=values.page_token_in(query.get("pageToken")),
        limit=values.page_size(query.get("maxResults")), keep=lambda row: True,
    )  # fmt: skip
    # fmt: skip
    out: dict[str, Any] = {
        "kind": "dns#changesListResponse",
        "changes": [dict(r.body) for r in rows],
    }
    if more is not None:
        out["nextPageToken"] = values.page_token_out(more)
    return out


async def change_get(call: Call, caller: Caller, route: Route) -> dict[str, Any]:
    project, name, seq = route.names
    values.check_prefix(caller.network_prefix, name)
    await _zone(call, project, name)
    if not seq.isdigit():
        raise values.missing("change", seq)
    # fmt: skip
    row = await store.must(
        call.session, SERVICE, project, "changes", f"{int(seq):010d}", "change", parent=name
    )
    return dict(row.body)


async def rrset_list(call: Call, caller: Caller, route: Route) -> dict[str, Any]:
    """The NS and SOA of the zone come first, on the first page only; then the stored record sets
    in name and type order, `maxResults` at a time."""
    project, name = route.names
    values.check_prefix(caller.network_prefix, name)
    zone = await _zone(call, project, name)
    query = paths.params(call.request.query)
    want_name = rdata.fqdn(query["name"]) if "name" in query else None
    want_type = query["type"].upper() if "type" in query else None
    token = values.page_token_in(query.get("pageToken"))
    limit = values.page_size(query.get("maxResults"))
    # fmt: skip
    apex = (
        []
        if token is not None
        else [rec for rec in _apex(zone) if _wanted(rec, want_name, want_type)]
    )
    statement = select(NetworkGoogleRecord).where(
        NetworkGoogleRecord.project == project, NetworkGoogleRecord.zone == name
    )  # fmt: skip
    if token is not None:
        # The token is the name and the type of the last record of the page; a name can hold
        # several types, so a name alone would skip the rest of that name.
        after_name, _, after_type = token.partition(" ")
        statement = statement.where(or_(
            NetworkGoogleRecord.name > after_name,
            and_(NetworkGoogleRecord.name == after_name, NetworkGoogleRecord.type > after_type),
        ))  # fmt: skip
    if want_name is not None:
        statement = statement.where(NetworkGoogleRecord.name == want_name)
    if want_type is not None:
        statement = statement.where(NetworkGoogleRecord.type == want_type)
    # fmt: skip
    statement = statement.order_by(NetworkGoogleRecord.name, NetworkGoogleRecord.type).limit(limit)
    stored = (await call.session.execute(statement)).scalars().all()
    out: dict[str, Any] = {
        "kind": "dns#resourceRecordSetsListResponse",
        "rrsets": [_out(rec) for rec in apex]
        + [_out(Rec(r.name, r.type, r.ttl, list(r.rrdatas))) for r in stored],  # fmt: skip
    }
    if len(stored) == limit:
        out["nextPageToken"] = values.page_token_out(f"{stored[-1].name} {stored[-1].type}")
    return out


def _wanted(rec: Rec, name: str | None, rtype: str | None) -> bool:
    return (name is None or rec.name == name) and (rtype is None or rec.type == rtype.upper())


async def _stored(
    call: Call, project: str, zone: str, name: str, rtype: str
) -> NetworkGoogleRecord | None:
    query = select(NetworkGoogleRecord).where(
        NetworkGoogleRecord.project == project, NetworkGoogleRecord.zone == zone,
        NetworkGoogleRecord.name == name, NetworkGoogleRecord.type == rtype,
    )  # fmt: skip
    return (await call.session.execute(query)).scalar_one_or_none()


async def rrset_get(call: Call, caller: Caller, route: Route) -> dict[str, Any]:
    project, zone_name, name, rtype = route.names
    values.check_prefix(caller.network_prefix, zone_name)
    zone = await _zone(call, project, zone_name)
    wanted = rdata.fqdn(name)
    rtype = rtype.upper()
    for rec in _apex(zone):
        if rec.name == wanted and rec.type == rtype:
            return _out(rec)
    row = await _stored(call, project, zone_name, wanted, rtype)
    if row is None:
        raise values.missing("record set", f"{wanted} {rtype}")
    return _out(Rec(row.name, row.type, row.ttl, list(row.rrdatas)))


async def _swap(
    call: Call, project: str, zone_name: str, adds: list[dict[str, Any]], dels: list[dict[str, Any]]
) -> dict[str, Any]:
    zone = await _zone(call, project, zone_name, lock=True)
    dns = _zone_dns(zone)
    add_recs = [_record(entry, dns) for entry in adds]
    del_recs = [_record(entry, dns) for entry in dels]
    await _apply(call.session, project, zone, add_recs, del_recs)
    return _out(add_recs[0]) if add_recs else {}


async def rrset_create(call: Call, caller: Caller, route: Route) -> dict[str, Any]:
    project, name = route.names
    values.check_prefix(caller.network_prefix, name)
    # fmt: skip
    body = values.json_body(
        call.request.body, google_network_settings().google_network_max_document_bytes
    )
    return await _swap(call, project, name, [body], [])


async def rrset_patch(call: Call, caller: Caller, route: Route) -> dict[str, Any]:
    project, zone_name, name, rtype = route.names
    values.check_prefix(caller.network_prefix, zone_name)
    # fmt: skip
    body = values.json_body(
        call.request.body, google_network_settings().google_network_max_document_bytes
    )
    wanted = rdata.fqdn(name)
    row = await _stored(call, project, zone_name, wanted, rtype.upper())
    if row is None:
        raise values.missing("record set", f"{wanted} {rtype.upper()}")
    old = {"name": row.name, "type": row.type, "ttl": row.ttl, "rrdatas": list(row.rrdatas)}
    body.setdefault("name", wanted)
    body.setdefault("type", rtype.upper())
    return await _swap(call, project, zone_name, [body], [old])


async def rrset_delete(call: Call, caller: Caller, route: Route) -> dict[str, Any]:
    project, zone_name, name, rtype = route.names
    values.check_prefix(caller.network_prefix, zone_name)
    wanted = rdata.fqdn(name)
    row = await _stored(call, project, zone_name, wanted, rtype.upper())
    if row is None:
        raise values.missing("record set", f"{wanted} {rtype.upper()}")
    old = {"name": row.name, "type": row.type, "ttl": row.ttl, "rrdatas": list(row.rrdatas)}
    await _swap(call, project, zone_name, [], [old])
    return {}


ROUTES: paths.Table = [
    ("GET", "projects/*", project_get),
    ("GET", "projects/*/managedZones", zone_list),
    ("POST", "projects/*/managedZones", zone_create),
    ("GET", "projects/*/managedZones/*", zone_get),
    ("PATCH", "projects/*/managedZones/*", zone_patch),
    ("PUT", "projects/*/managedZones/*", zone_update),
    ("DELETE", "projects/*/managedZones/*", zone_delete),
    ("GET", "projects/*/managedZones/*/changes", change_list),
    ("POST", "projects/*/managedZones/*/changes", change_create),
    ("GET", "projects/*/managedZones/*/changes/*", change_get),
    ("GET", "projects/*/managedZones/*/rrsets", rrset_list),
    ("POST", "projects/*/managedZones/*/rrsets", rrset_create),
    ("GET", "projects/*/managedZones/*/rrsets/*/*", rrset_get),
    ("PATCH", "projects/*/managedZones/*/rrsets/*/*", rrset_patch),
    ("DELETE", "projects/*/managedZones/*/rrsets/*/*", rrset_delete),
    ("GET", "projects/*/managedZones/*/operations", zone_op_list),
    ("GET", "projects/*/managedZones/*/operations/*", op_get),
    ("GET", "projects/*/operations", op_list),
    ("GET", "projects/*/operations/*", op_get),
    ("DELETE", "projects/*/operations/*", op_delete),
    ("POST", "projects/*/operations/*:cancel", op_cancel),
]
