"""DNS record sets of a zone, as Oracle's calls shape them: a record set is every value of one name
and one type, and each value is one record in the answer. The set is one row, so a change of a set
runs under the row lock of the zone.

A name must be inside the zone. The apex NS and SOA are written by the zone and cannot be sent.
Record types are the ones our DNS server answers (A, AAAA, CNAME, MX, NS below the apex, PTR, SRV,
TXT, SPF and CAA); the data of each is checked by the DNS part. The patch operations ADD, REMOVE,
PROHIBIT and REQUIRE act in the order sent, and one failed check undoes the whole call.

A change of records raises the serial of the zone by one, so the DNS server answers the new data
after its next refresh."""

import hashlib
import secrets
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from starlette.responses import Response

from app.cloud.call import Refused
from app.cloud.network import google_dns_data as rdata
from app.cloud.network import oracle_common as common
from app.cloud.network.oracle_dns import fqdn, zone_of
from app.cloud.network.tables_oracle import NetworkOracleRecord
from app.cloud.topics.oracle_shape import Req, conflict, invalid, not_found, reply

SWITCH = ("oracle_network_dns_enabled", "ORACLE_NETWORK_DNS_ENABLED")
TTL_MAX = 2147483647
OPERATIONS = frozenset({"ADD", "REMOVE", "PROHIBIT", "REQUIRE"})
MAX_ITEMS = 1000
Doc = dict[str, Any]


def _items(body: Doc) -> list[Doc]:
    items = body.get("items")
    if not isinstance(items, list) or len(items) > MAX_ITEMS:
        raise invalid(f"The items must be a list of at most {MAX_ITEMS} records.")
    if not all(isinstance(item, dict) for item in items):
        raise invalid("Each item must be an object.")
    return items


def _ttl(value: object) -> int:
    if not isinstance(value, int) or isinstance(value, bool) or not 0 <= value <= TTL_MAX:
        raise invalid("The ttl of a record must be a whole number of seconds.")
    return value


def _checked(rtype: str, values: list[str]) -> list[str]:
    """The values in the form the DNS server answers with, or a 400 with the reason."""
    try:
        return rdata.check(rtype, values)
    except Refused as refused:
        raise invalid(refused.message) from None


def _name_in(zone: str, domain: str) -> str:
    """The name with its dot, which must be the zone or inside it, and not its apex NS or SOA."""
    name = fqdn(domain)
    if name != zone and not name.endswith(f".{zone}"):
        raise invalid("The name of a record must be inside its zone.")
    return name


def _rtype(value: object) -> str:
    if not isinstance(value, str) or value.upper() not in rdata.CODES:
        raise invalid("The record type is not one our DNS server answers.")
    return value.upper()


def _apex_check(zone: str, name: str, rtype: str) -> None:
    if name == zone and rtype in ("NS", "SOA"):
        raise invalid("The NS and SOA records of the zone itself are written by the zone.")


def _digest(name: str, rtype: str, ttl: int, values: list[str]) -> str:
    text = "\n".join([name, rtype, str(ttl), *values])
    return hashlib.sha256(text.encode()).hexdigest()[:32]


async def _set_row(session: AsyncSession, zone_id: str, name: str, rtype: str) -> Any:
    query = select(NetworkOracleRecord).where(
        NetworkOracleRecord.zone_id == zone_id,
        NetworkOracleRecord.domain == name,
        NetworkOracleRecord.rtype == rtype,
    )
    return (await session.execute(query.with_for_update())).scalar_one_or_none()


async def _store(
    session: AsyncSession, zone_id: str, name: str, rtype: str, ttl: int, values: list[str]
) -> None:
    """Writes one record set, or removes it when no value is left."""
    row = await _set_row(session, zone_id, name, rtype)
    if not values:
        if row is not None:
            await session.delete(row)
        return
    checked = _checked(rtype, values)
    version = secrets.token_hex(8)
    digest = _digest(name, rtype, ttl, checked)
    if row is None:
        record = NetworkOracleRecord(
            zone_id=zone_id,
            domain=name,
            rtype=rtype,
            ttl=ttl,
            rdata=checked,
            record_hash=digest,
            rrset_version=version,
        )
        session.add(record)
        return
    row.ttl, row.rdata = ttl, checked
    row.record_hash, row.rrset_version = digest, version


def _group(zone: str, items: list[Doc]) -> dict[tuple[str, str], tuple[int, list[str]]]:
    """Groups the records of a call into sets, checking each name, type and TTL."""
    sets: dict[tuple[str, str], tuple[int, list[str]]] = {}
    for item in items:
        name = _name_in(zone, str(item.get("domain", "")))
        rtype = _rtype(item.get("rtype"))
        _apex_check(zone, name, rtype)
        ttl = _ttl(item.get("ttl"))
        value = item.get("rdata")
        if not isinstance(value, str):
            raise invalid("Each record needs its rdata as text.")
        known = sets.get((name, rtype))
        if known is not None and known[0] != ttl:
            raise invalid("Every record of one set needs the same ttl.")
        values = known[1] if known is not None else []
        sets[(name, rtype)] = (ttl, [*values, value])
    return sets


def _view(row: Any) -> list[Doc]:
    return [
        {
            "domain": row.domain,
            "rtype": row.rtype,
            "ttl": row.ttl,
            "rdata": value,
            "rrsetVersion": row.rrset_version,
            "recordHash": row.record_hash,
            "isProtected": False,
        }
        for value in row.rdata
    ]


async def _rows(
    req: Req, zone_id: str, name: str | None = None, rtype: str | None = None
) -> list[Any]:
    query = select(NetworkOracleRecord).where(NetworkOracleRecord.zone_id == zone_id)
    if name is not None:
        query = query.where(NetworkOracleRecord.domain == name)
    if rtype is not None:
        query = query.where(NetworkOracleRecord.rtype == rtype)
    rows = await req.session.execute(query.order_by(NetworkOracleRecord.id))
    return list(rows.scalars())


async def _replace(req: Req, zone_id: str, name: str, sets: dict[Any, Any]) -> None:
    """Removes every record set of one name, then writes the sets of the call."""
    for row in await _rows(req, zone_id, name):
        await req.session.delete(row)
    for (set_name, rtype), (ttl, values) in sets.items():
        await _store(req.session, zone_id, set_name, rtype, ttl, values)


def _bump(row: Any) -> None:
    row.serial = int(row.serial) + 1


async def get_zone_records(req: Req) -> Response:
    common.switched_on(*SWITCH)
    zone = await zone_of(req)
    rows = await _rows(req, zone.id)
    return reply(req, 200, {"items": [item for row in rows for item in _view(row)]})


async def get_domain_records(req: Req) -> Response:
    common.switched_on(*SWITCH)
    zone = await zone_of(req)
    rows = await _rows(req, zone.id, _name_in(zone.name, req.args["domain"]))
    if not rows:
        raise not_found()
    return reply(req, 200, {"items": [item for row in rows for item in _view(row)]})


async def get_rrset(req: Req) -> Response:
    common.switched_on(*SWITCH)
    zone = await zone_of(req)
    name = _name_in(zone.name, req.args["domain"])
    rows = await _rows(req, zone.id, name, _rtype(req.args["rtype"]))
    if not rows:
        raise not_found()
    return reply(req, 200, {"items": _view(rows[0])})


async def _answer(req: Req, zone_id: str, name: str | None = None) -> Response:
    """The records after a change, as the call answers them: all of the zone, or of one name."""
    rows = await _rows(req, zone_id, name)
    return reply(req, 200, {"items": [item for row in rows for item in _view(row)]})


async def update_zone_records(req: Req) -> Response:
    common.switched_on(*SWITCH)
    zone = await zone_of(req, lock=True)
    sets = _group(zone.name, _items(req.body))
    for row in await _rows(req, zone.id):
        await req.session.delete(row)
    for (name, rtype), (ttl, values) in sets.items():
        await _store(req.session, zone.id, name, rtype, ttl, values)
    _bump(zone)
    return await _answer(req, zone.id)


async def update_domain_records(req: Req) -> Response:
    common.switched_on(*SWITCH)
    zone = await zone_of(req, lock=True)
    name = _name_in(zone.name, req.args["domain"])
    items = _items(req.body)
    for item in items:
        if _name_in(zone.name, str(item.get("domain", ""))) != name:
            raise invalid("Every record sent must have the name of the path.")
    await _replace(req, zone.id, name, _group(zone.name, items))
    _bump(zone)
    return await _answer(req, zone.id, name)


async def update_rrset(req: Req) -> Response:
    common.switched_on(*SWITCH)
    zone = await zone_of(req, lock=True)
    name = _name_in(zone.name, req.args["domain"])
    rtype = _rtype(req.args["rtype"])
    items = _items(req.body)
    for item in items:
        if _name_in(zone.name, str(item.get("domain", ""))) != name:
            raise invalid("Every record sent must have the name of the path.")
        if _rtype(item.get("rtype")) != rtype:
            raise invalid("Every record sent must have the type of the path.")
    sets = _group(zone.name, items)
    for row in await _rows(req, zone.id, name, rtype):
        await req.session.delete(row)
    for (set_name, set_type), (ttl, values) in sets.items():
        await _store(req.session, zone.id, set_name, set_type, ttl, values)
    _bump(zone)
    return await _answer(req, zone.id, name)


async def delete_zone_records(req: Req) -> Response:
    common.switched_on(*SWITCH)
    zone = await zone_of(req, lock=True)
    name = _name_in(zone.name, req.args["domain"])
    rows = await _rows(req, zone.id, name)
    if not rows:
        raise not_found()
    for row in rows:
        await req.session.delete(row)
    _bump(zone)
    return reply(req, 204)


async def delete_rrset(req: Req) -> Response:
    common.switched_on(*SWITCH)
    zone = await zone_of(req, lock=True)
    name = _name_in(zone.name, req.args["domain"])
    rows = await _rows(req, zone.id, name, _rtype(req.args["rtype"]))
    if not rows:
        raise not_found()
    for row in rows:
        await req.session.delete(row)
    _bump(zone)
    return reply(req, 204)


def _path_matches(item: Doc, zone: str, name: str | None, rtype: str | None) -> None:
    """A record sent under a path must name that path. One that names another is refused, and not
    written under the path's name as if it had matched."""
    if name is not None and _name_in(zone, str(item.get("domain", name))) != name:
        raise invalid("Every record sent must have the name of the path.")
    if rtype is not None and item.get("rtype") is not None and _rtype(item["rtype"]) != rtype:
        raise invalid("Every record sent must have the type of the path.")


async def patch_records(req: Req, domain: str | None = None, rtype: str | None = None) -> Response:
    """The four patch calls: the operations are checked and applied in order, in one call."""
    common.switched_on(*SWITCH)
    zone = await zone_of(req, lock=True)
    fixed_name = None if domain is None else _name_in(zone.name, domain)
    fixed_type = None if rtype is None else _rtype(rtype)
    for item in _items(req.body):
        op = str(item.get("operation", "")).upper()
        if op not in OPERATIONS:
            raise invalid("The operation must be ADD, REMOVE, PROHIBIT or REQUIRE.")
        _path_matches(item, zone.name, fixed_name, fixed_type)
        name = fixed_name or _name_in(zone.name, str(item.get("domain", "")))
        kind = fixed_type or _rtype(item.get("rtype"))
        _apex_check(zone.name, name, kind)
        await _operate(req, zone, op, name, kind, item)
    _bump(zone)
    return await _answer(req, zone.id, fixed_name)


async def _operate(req: Req, zone: Any, op: str, name: str, kind: str, item: Doc) -> None:
    row = await _set_row(req.session, zone.id, name, kind)
    current = list(row.rdata) if row is not None else []
    value = item.get("rdata")
    if op in ("ADD", "REMOVE") and not isinstance(value, str):
        raise invalid("ADD and REMOVE need the rdata of the record.")
    if op == "PROHIBIT" and current and (value is None or value in current):
        raise conflict("A prohibited record is present, so nothing was changed.")
    if op == "REQUIRE" and (not current or (value is not None and value not in current)):
        raise conflict("A required record is missing, so nothing was changed.")
    if op == "ADD":
        ttl = _ttl(item.get("ttl"))
        values = current if value in current else [*current, str(value)]
        await _store(req.session, zone.id, name, kind, ttl, values)
    if op == "REMOVE" and row is not None and value in current:
        left = [each for each in current if each != value]
        await _store(req.session, zone.id, name, kind, row.ttl, left)


async def patch_zone(req: Req) -> Response:
    return await patch_records(req)


async def patch_domain(req: Req) -> Response:
    return await patch_records(req, domain=req.args["domain"])


async def patch_rrset(req: Req) -> Response:
    return await patch_records(req, domain=req.args["domain"], rtype=req.args["rtype"])
