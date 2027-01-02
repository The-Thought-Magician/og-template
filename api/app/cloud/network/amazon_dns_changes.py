"""Route 53 record sets and change batches: ChangeResourceRecordSets (CREATE, DELETE and UPSERT,
all or nothing), ListResourceRecordSets and GetChange.

A batch is applied in order inside the call's transaction, so a refusal of any change undoes the
whole batch. A name has one set per type; a CNAME cannot share its name with another type. Each
value is checked for its type, and a record type this server does not serve is refused by name.
"""

import ipaddress
import re
from collections.abc import Awaitable, Callable
from datetime import datetime
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.cloud import auth
from app.cloud.call import Refused
from app.cloud.network.amazon_common import ALNUM_UPPER, Ask, may_use, random_id
from app.cloud.network.amazon_dns_names import fqdn, zone, zone_id_of
from app.cloud.network.amazon_dns_xml import items, text
from app.cloud.network.tables_amazon import NetworkChange, NetworkRecord, NetworkZone

TYPES = ("A", "AAAA", "CNAME", "MX", "NS", "PTR", "SRV", "TXT", "CAA", "SPF")
MAX_CHANGES = 1000
MAX_VALUES = 400
MAX_VALUE = 4000
REFUSED_FIELDS = (
    "AliasTarget",
    "SetIdentifier",
    "Weight",
    "Region",
    "Failover",
    "GeoLocation",
    "MultiValueAnswer",
    "HealthCheckId",
    "TrafficPolicyInstanceId",
    "CidrRoutingConfig",
    "GeoProximityLocation",
)
SHAPE = {
    "MX": re.compile(r"\d{1,5} \S+"),
    "SRV": re.compile(r"\d{1,5} \d{1,5} \d{1,5} \S+"),
    "CAA": re.compile(r'\d{1,3} [a-z]+ ".*"'),
}
Answer = tuple[str, int, dict[str, Any] | None, str | None]
Handler = Callable[[Ask], Awaitable[Answer]]


def _bad(message: str, code: str = "InvalidChangeBatch") -> Refused:
    return Refused(code, message, 400)


def change_json(row: NetworkChange) -> dict[str, Any]:
    return {
        "Id": f"/change/{row.id}",
        "Status": "INSYNC",
        "SubmittedAt": row.submitted_at.strftime("%Y-%m-%dT%H:%M:%S.000Z"),
    }


async def new_change(
    session: AsyncSession, zone_id: str, comment: str | None, now: datetime
) -> dict[str, Any]:
    """Keeps a change so GetChange can answer for it, and returns its ChangeInfo."""
    change_id = "C" + random_id(ALNUM_UPPER, 13)
    row = NetworkChange(id=change_id, zone_id=zone_id, comment=comment, submitted_at=now)
    session.add(row)
    return change_json(row)


async def change_info(session: AsyncSession, caller: auth.Caller, change_id: str) -> dict[str, Any]:
    row = await session.scalar(select(NetworkChange).where(NetworkChange.id == change_id))
    zone_row = None
    if row is not None:
        zone_row = await session.scalar(select(NetworkZone).where(NetworkZone.id == row.zone_id))
    # A change of a zone outside the key's prefix is unknown to that key.
    if row is None or zone_row is None or not may_use(caller, zone_row.name):
        raise Refused("NoSuchChange", "No change found with ID: " + change_id, 404)
    return change_json(row)


async def record_sets_of(session: AsyncSession, zone_id: str) -> list[NetworkRecord]:
    rows = await session.scalars(select(NetworkRecord).where(NetworkRecord.zone_id == zone_id))
    return list(rows)


def _check_values(kind: str, values: list[str]) -> None:
    """Each value must fit its record type, as Route 53 reads it."""
    if not values or len(values) > MAX_VALUES:
        raise _bad(f"A {kind} record set needs between 1 and {MAX_VALUES} values.")
    if sum(len(v) for v in values) > MAX_VALUE:
        raise _bad("The values of a record set are too long.")
    if kind == "CNAME" and len(values) != 1:
        raise _bad("A CNAME record set holds exactly one value.")
    for value in values:
        if kind == "A":
            _ip(value, ipaddress.IPv4Address, "an IPv4 address")
        elif kind == "AAAA":
            _ip(value, ipaddress.IPv6Address, "an IPv6 address")
        elif kind in ("TXT", "SPF"):
            if len(value) < 2 or not (value.startswith('"') and value.endswith('"')):
                raise _bad(f"A {kind} value is a quoted string.")
        elif kind in SHAPE and SHAPE[kind].fullmatch(value) is None:
            raise _bad(f"That is not a valid {kind} value.")
        elif not value:
            raise _bad(f"A {kind} value cannot be empty.")


def _ip(value: str, kind: type, label: str) -> None:
    try:
        if not isinstance(ipaddress.ip_address(value), kind):
            raise ValueError(value)
    except ValueError:
        raise _bad(f"That is not {label}.") from None


def _record_of(zone_name: str, raw: dict[str, Any]) -> tuple[str, str, int | None, list[str]]:
    """One record set of a change, checked. Its name must be inside the zone."""
    for key in REFUSED_FIELDS:
        if key in raw:
            raise Refused("UnsupportedOperation", f"{key} records are not served here.", 400)
    name = fqdn(text(raw, "Name"), "Name")
    if name != zone_name and not name.endswith("." + zone_name):
        raise _bad(f"The name {name} is not inside the zone {zone_name}.")
    kind = text(raw, "Type", "")
    if kind not in TYPES:
        raise Refused("UnsupportedOperation", f"The record type {kind} is not served here.", 400)
    ttl_text = text(raw, "TTL")
    ttl = None
    if ttl_text is not None:
        if not ttl_text.isdigit() or int(ttl_text) > 2147483647:
            raise _bad("The TTL must be a whole number of seconds.")
        ttl = int(ttl_text)
    values = [
        text(item, "Value", "") or ""
        for item in items(raw.get("ResourceRecords") or {}, "ResourceRecord")
    ]
    return name, kind, ttl, values


async def _existing(
    session: AsyncSession, zone_id: str, name: str, kind: str
) -> NetworkRecord | None:
    return await session.scalar(
        select(NetworkRecord).where(
            NetworkRecord.zone_id == zone_id, NetworkRecord.name == name, NetworkRecord.type == kind
        )
    )


async def _types_at(session: AsyncSession, zone_id: str, name: str) -> set[str]:
    rows = await session.scalars(
        select(NetworkRecord.type).where(
            NetworkRecord.zone_id == zone_id, NetworkRecord.name == name
        )
    )
    return set(rows)


async def _apply(
    session: AsyncSession,
    zone_row: NetworkZone,
    action: str,
    name: str,
    kind: str,
    ttl: int | None,
    values: list[str],
) -> None:
    if kind == "SOA" or (name == zone_row.name and kind == "NS"):
        raise _bad("The start of authority and the apex name servers are managed by the server.")
    if action == "DELETE" and not values:
        raise _bad("A delete needs the values of the record set.")
    if action != "DELETE":
        _check_values(kind, values)
        if ttl is None:
            raise _bad("A record set needs a TTL.")
    found = await _existing(session, zone_row.id, name, kind)
    if action == "CREATE":
        if found is not None:
            raise _bad(f"Tried to create resource record set {name} {kind} but it already exists.")
        session.add(
            NetworkRecord(zone_id=zone_row.id, name=name, type=kind, ttl=ttl, values=values)
        )
    elif action == "DELETE":
        if found is None:
            raise _bad(f"Tried to delete resource record set {name} {kind} but it was not found.")
        if sorted(found.values) != sorted(values) or (ttl is not None and found.ttl != ttl):
            raise _bad(
                f"Tried to delete resource record set {name} {kind} "
                "but the values provided do not match."
            )
        await session.delete(found)
    else:
        if found is None:
            session.add(
                NetworkRecord(zone_id=zone_row.id, name=name, type=kind, ttl=ttl, values=values)
            )
        else:
            found.ttl, found.values = ttl, values
    await session.flush()
    types = await _types_at(session, zone_row.id, name)
    if "CNAME" in types and len(types) > 1:
        raise _bad(f"A CNAME cannot share the name {name} with other record types.")


async def change_batch(ask: Ask) -> Answer:
    row = await zone(ask, zone_id_of(ask.path["zone"]), lock=True)
    body = ask.params.get("ChangeResourceRecordSetsRequest", ask.params)
    batch = body.get("ChangeBatch") or {}
    if not isinstance(batch, dict):
        raise _bad("The ChangeBatch is not well formed.")
    changes = items(batch.get("Changes") or {}, "Change")
    if not changes or len(changes) > MAX_CHANGES:
        raise _bad(f"A batch holds between 1 and {MAX_CHANGES} changes.")
    comment = text(batch, "Comment")
    for change in changes:
        action = text(change, "Action", "")
        if action not in ("CREATE", "DELETE", "UPSERT"):
            raise _bad("The action of a change is CREATE, DELETE or UPSERT.")
        record = change.get("ResourceRecordSet")
        if not isinstance(record, dict):
            raise _bad("A change has no ResourceRecordSet.")
        name, kind, ttl, values = _record_of(row.name, record)
        await _apply(ask.session, row, action, name, kind, ttl, values)
    info = await new_change(ask.session, row.id, comment, ask.now)
    return "ChangeResourceRecordSetsResponse", 200, {"ChangeInfo": info}, None


def _reverse_key(name: str) -> tuple[str, ...]:
    """Route 53's order: the labels read from the top of the name, so a zone's names sit
    together."""
    return tuple(reversed(name.rstrip(".").split(".")))


async def list_record_sets(ask: Ask) -> Answer:
    row = await zone(ask, zone_id_of(ask.path["zone"]))
    if "identifier" in ask.query:
        raise Refused("UnsupportedOperation", "Set identifiers are not served here.", 400)
    raw_max = ask.query.get("maxitems", "300")
    if not raw_max.isdigit() or not 1 <= int(raw_max) <= 300:
        raise _bad("maxitems must be from 1 to 300.", "InvalidInput")
    limit = int(raw_max)
    records = sorted(
        await record_sets_of(ask.session, row.id), key=lambda r: (_reverse_key(r.name), r.type)
    )
    start_name = ask.query.get("startrecordname")
    start_type = ask.query.get("startrecordtype", "")
    if start_name is not None:
        start = (_reverse_key(start_name), start_type)
        records = [r for r in records if (_reverse_key(r.name), r.type) >= start]
    page, rest = records[:limit], records[limit:]
    out: dict[str, Any] = {
        "ResourceRecordSets": {"ResourceRecordSet": [_set_json(r) for r in page]},
        "IsTruncated": bool(rest),
        "MaxItems": str(limit),
    }
    if rest:
        out["NextRecordName"] = rest[0].name
        out["NextRecordType"] = rest[0].type
    return "ListResourceRecordSetsResponse", 200, out, None


def _set_json(record: NetworkRecord) -> dict[str, Any]:
    body: dict[str, Any] = {"Name": record.name, "Type": record.type, "TTL": record.ttl}
    body["ResourceRecords"] = {"ResourceRecord": [{"Value": v} for v in record.values]}
    return body


HANDLERS: dict[tuple[str, str], Handler] = {
    ("POST", "/2013-04-01/hostedzone/{zone}/rrset"): change_batch,
    ("GET", "/2013-04-01/hostedzone/{zone}/rrset"): list_record_sets,
}
