"""Certificate Manager's DNS authorizations and certificate issuance configs, run here as follows.

A DNS authorization names one domain and gives one CNAME record for the owner to put in that
domain's zone: `_acme-challenge.<domain>.` points at `<token>.<DNS suffix>.`. A managed certificate
that lists the authorization is issued only when that record is in a zone our DNS server answers
from. The check is ours, not Google's, and until the record is there the call is refused with a
plain sentence. PER_PROJECT_RECORD is refused, because it needs a record set per project.

An issuance config sets the lifetime (whole days) and the key algorithm of the managed certificates
that use it. Our authority applies the lifetime. An ACME server sets its own lifetime, so there the
lifetime is only checked. Our authority makes RSA_2048 keys and the ACME path makes ECDSA_P256 keys,
so a config whose key the issuer does not make is refused when a certificate uses it. Google's
certificate authority service is refused."""

import hashlib
import re
from dataclasses import dataclass
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from app.cloud.auth import Caller
from app.cloud.call import Call
from app.cloud.network import authority, dns_server
from app.cloud.network import google_certs_common as common
from app.cloud.network import google_dns_data as rdata
from app.cloud.network import google_store as store
from app.cloud.network import google_values as values
from app.cloud.network.acme import NAME
from app.cloud.network.google_certs_common import CERTS, DNS_AUTHS, ISSUERS, SERVICE
from app.cloud.network.google_path import Route, Table
from app.cloud.network.settings_acme import acme_settings
from app.cloud.network.settings_amazon import network_settings

RSA_2048, ECDSA_P256 = "RSA_2048", "ECDSA_P256"
KEY_ALGORITHMS = (RSA_2048, ECDSA_P256)
DAY = 86400
MAX_DAYS = authority.LEAF_MAX_DAYS
DURATION = re.compile(r"^([1-9][0-9]{0,8})s$")
CNAME = rdata.CODES["CNAME"]


@dataclass(frozen=True)
class Plan:
    """What a managed certificate takes from its references: the lifetime in days, the full names
    of its DNS authorizations, and the full name of its issuance config, if it has one."""

    days: int
    authorizations: list[str]
    issuance: str | None


def _domain(body: dict[str, Any]) -> str:
    domain = str(body.get("domain", "")).lower()
    if not NAME.match(domain):
        raise values.invalid(
            "The domain must be a plain DNS name, such as example.com; wildcards are not run here."
        )  # noqa: E501
    return domain


def _record_target(project: str, location: str, name: str) -> str:
    """The name the CNAME points at: a token of this authorization, under our DNS suffix."""
    token = hashlib.sha256(f"{project}/{location}/{name}".encode()).hexdigest()[:20]
    return f"{token}.{network_settings().network_dns_suffix}."


def _auth_doc(
    project: str, location: str, name: str, body: dict[str, Any], now: Any
) -> dict[str, Any]:  # noqa: E501
    kind = body.get("type", "FIXED_RECORD")
    if kind == "PER_PROJECT_RECORD":
        raise values.not_built(
            "PER_PROJECT_RECORD needs a record set for each project, which is not run here."
        )  # noqa: E501
    if kind not in ("FIXED_RECORD", "TYPE_UNSPECIFIED"):
        raise values.invalid("type must be FIXED_RECORD.")
    domain = _domain(body)
    stamped = values.stamp(now)
    return {
        "name": common.full_name(project, location, DNS_AUTHS, name),
        "description": str(body.get("description", "")),
        "labels": common.labels_of(body),
        "domain": domain,
        "type": "FIXED_RECORD",
        "dnsResourceRecord": {
            "name": f"_acme-challenge.{domain}.",
            "type": "CNAME",
            "data": _record_target(project, location, name),
        },
        "createTime": stamped,
        "updateTime": stamped,
    }


def _lifetime_days(value: Any) -> int:
    match = DURATION.match(str(value or ""))
    if not match:
        raise values.invalid(
            "The lifetime must be a whole number of days in seconds, such as 7776000s."
        )  # noqa: E501
    seconds = int(match.group(1))
    if seconds % DAY or not 1 <= seconds // DAY <= MAX_DAYS:
        raise values.invalid(f"The lifetime must be 1 to {MAX_DAYS} whole days.")
    return seconds // DAY


def _window(value: Any) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or not 1 <= value <= 99:
        raise values.invalid("rotationWindowPercentage must be a whole number from 1 to 99.")
    return value


def _issuer_doc(
    project: str, location: str, name: str, body: dict[str, Any], now: Any
) -> dict[str, Any]:  # noqa: E501
    key = body.get("keyAlgorithm")
    if key not in KEY_ALGORITHMS:
        raise values.invalid("keyAlgorithm must be RSA_2048 or ECDSA_P256.")
    if body.get("certificateAuthorityConfig"):
        raise values.not_built(
            "Google's certificate authority service is not run here; "
            "certificates come from our own authority or the ACME address."
        )
    days = _lifetime_days(body.get("lifetime"))
    stamped = values.stamp(now)
    return {
        "name": common.full_name(project, location, ISSUERS, name),
        "description": str(body.get("description", "")),
        "labels": common.labels_of(body),
        "keyAlgorithm": key,
        "lifetime": f"{days * DAY}s",
        "rotationWindowPercentage": _window(body.get("rotationWindowPercentage")),
        "certificateAuthorityConfig": {},
        "createTime": stamped,
        "updateTime": stamped,
    }


def _short(item: Any, project: str, location: str, collection: str) -> str:
    """The name of a reference, which must be a full name in this project and location."""
    parts = str(item).split("/")
    ok = (
        len(parts) == 6
        and parts[0] == "projects"
        and parts[1] == project
        and parts[2] == "locations"
        and parts[3] == location
        and parts[4] == collection
    )
    if not ok:
        raise values.invalid(f"{item} must be a {collection} name in this project and location.")
    values.check_name(parts[5], collection)
    return parts[5]


def _dot(name: str) -> str:
    name = name.lower()
    return name if name.endswith(".") else name + "."


def _published(zones: list[dns_server.Zone], name: str, target: str) -> bool:
    """Whether a zone we answer from holds the CNAME `name` pointing at `target`."""
    wanted = _dot(target)
    for zone in zones:
        _ttl, data = zone.rrsets.get((name, CNAME), (0, []))
        if any(_dot(value) == wanted for value in data):
            return True
    return False


async def _records_present(session: AsyncSession, rows: list[Any]) -> None:
    zones = await dns_server.zones(session)
    for row in rows:
        record = row.body["dnsResourceRecord"]
        if not _published(zones, record["name"], record["data"]):
            raise values.precondition(
                f"The CNAME record {record['name']} must point at {record['data']} in a zone on this machine first."  # noqa: E501
            )


async def plan(
    session: AsyncSession,
    project: str,
    location: str,
    managed: dict[str, Any],
    domains: list[str],
    default_days: int,
) -> Plan:  # noqa: E501
    """Checks the references of a managed certificate and works out its lifetime. Raises with a
    plain sentence when a domain has no authorization, when a record is not published, or when the
    config's key is not one this machine's issuer makes."""
    shorts = [
        _short(item, project, location, DNS_AUTHS)
        for item in managed.get("dnsAuthorizations") or []
    ]
    rows = [
        await store.must(
            session, SERVICE, project, DNS_AUTHS, name, "DNS authorization", location=location
        )
        for name in shorts
    ]  # noqa: E501
    covered = {row.body["domain"] for row in rows}
    for domain in domains:
        if rows and domain not in covered:
            raise values.invalid(f"No DNS authorization of this certificate covers {domain}.")
    if rows:
        await _records_present(session, rows)
    days, issuance = default_days, None
    if managed.get("issuanceConfig"):
        short = _short(managed["issuanceConfig"], project, location, ISSUERS)
        row = await store.must(
            session,
            SERVICE,
            project,
            ISSUERS,
            short,
            "certificate issuance config",
            location=location,
        )  # noqa: E501
        issuer_key = ECDSA_P256 if acme_settings().network_acme_directory else RSA_2048
        if row.body["keyAlgorithm"] != issuer_key:
            raise values.not_built(
                f"This machine's certificates use {issuer_key} keys, "
                f"and the config asks for {row.body['keyAlgorithm']}."
            )
        days = int(row.body["lifetime"][:-1]) // DAY
        issuance = row.body["name"]
    names = [common.full_name(project, location, DNS_AUTHS, name) for name in shorts]
    return Plan(days=days, authorizations=names, issuance=issuance)


async def _used(session: AsyncSession, field: str, full: str) -> bool:
    """Whether a certificate uses the full name in its managed `field`, a name or a list."""
    for cert in await store.everything(session, SERVICE, CERTS):
        used = (cert.body.get("managed") or {}).get(field)
        if full in (used if isinstance(used, list) else [used]):
            return True
    return False


# --- DNS authorizations ---------------------------------------------------------------------


async def auth_list(call: Call, caller: Caller, route: Route) -> dict[str, Any]:
    return await common.listing_of(call, caller, route, DNS_AUTHS, "dnsAuthorizations", None)


async def auth_create(call: Call, caller: Caller, route: Route) -> dict[str, Any]:
    project, location = route.names
    name = common.id_of(call, "dnsAuthorizationId", "DNS authorization")
    values.check_prefix(caller.network_prefix, name)
    doc = _auth_doc(project, location, name, common.json_of(call), call.now)
    await store.create(
        call.session,
        SERVICE,
        project,
        DNS_AUTHS,
        name,
        doc,
        call.now,
        kind="DNS authorization",
        location=location,
    )  # noqa: E501
    return await common.op_of(call, project, location, "create", doc["name"], doc)


async def auth_get(call: Call, caller: Caller, route: Route) -> dict[str, Any]:
    project, location, name = route.names
    values.check_prefix(caller.network_prefix, name)
    row = await store.must(
        call.session, SERVICE, project, DNS_AUTHS, name, "DNS authorization", location=location
    )  # noqa: E501
    return dict(row.body)


async def auth_patch(call: Call, caller: Caller, route: Route) -> dict[str, Any]:
    project, location, name = route.names
    values.check_prefix(caller.network_prefix, name)
    body = common.json_of(call)
    row = await store.must(
        call.session,
        SERVICE,
        project,
        DNS_AUTHS,
        name,
        "DNS authorization",
        location=location,
        lock=True,
    )  # noqa: E501
    for key in ("domain", "type", "dnsResourceRecord"):
        if key in body and body[key] != row.body.get(key):
            raise values.precondition(
                f"The {key} of a DNS authorization cannot change; make a new one."
            )  # noqa: E501
    new = dict(row.body)
    if "description" in body:
        new["description"] = str(body["description"])
    if "labels" in body:
        new["labels"] = common.labels_of(body)
    new["updateTime"] = values.stamp(call.now)
    await store.save(call.session, row, new, call.now)
    return await common.op_of(call, project, location, "update", new["name"], new)


async def auth_delete(call: Call, caller: Caller, route: Route) -> dict[str, Any]:
    project, location, name = route.names
    values.check_prefix(caller.network_prefix, name)
    row = await store.must(
        call.session,
        SERVICE,
        project,
        DNS_AUTHS,
        name,
        "DNS authorization",
        location=location,
        lock=True,
    )  # noqa: E501
    full = row.body["name"]
    if await _used(call.session, "dnsAuthorizations", full):
        raise values.precondition(
            "A certificate uses this DNS authorization; remove it from the certificate first."
        )  # noqa: E501
    await store.remove(call.session, row)
    return await common.op_of(call, project, location, "delete", full, {})


# --- Certificate issuance configs -----------------------------------------------------------


async def issuer_list(call: Call, caller: Caller, route: Route) -> dict[str, Any]:
    return await common.listing_of(call, caller, route, ISSUERS, "certificateIssuanceConfigs", None)


async def issuer_create(call: Call, caller: Caller, route: Route) -> dict[str, Any]:
    project, location = route.names
    name = common.id_of(call, "certificateIssuanceConfigId", "certificate issuance config")
    values.check_prefix(caller.network_prefix, name)
    doc = _issuer_doc(project, location, name, common.json_of(call), call.now)
    await store.create(
        call.session,
        SERVICE,
        project,
        ISSUERS,
        name,
        doc,
        call.now,
        kind="certificate issuance config",
        location=location,
    )  # noqa: E501
    return await common.op_of(call, project, location, "create", doc["name"], doc)


async def issuer_get(call: Call, caller: Caller, route: Route) -> dict[str, Any]:
    project, location, name = route.names
    values.check_prefix(caller.network_prefix, name)
    row = await store.must(
        call.session,
        SERVICE,
        project,
        ISSUERS,
        name,
        "certificate issuance config",
        location=location,
    )  # noqa: E501
    return dict(row.body)


async def issuer_patch(call: Call, caller: Caller, route: Route) -> dict[str, Any]:
    project, location, name = route.names
    values.check_prefix(caller.network_prefix, name)
    body = common.json_of(call)
    if body.get("certificateAuthorityConfig"):
        raise values.not_built("Google's certificate authority service is not run here.")
    row = await store.must(
        call.session,
        SERVICE,
        project,
        ISSUERS,
        name,
        "certificate issuance config",
        location=location,
        lock=True,
    )  # noqa: E501
    new = dict(row.body)
    if "keyAlgorithm" in body and body["keyAlgorithm"] != new["keyAlgorithm"]:
        raise values.precondition(
            "The key algorithm of an issuance config cannot change; make a new config."
        )  # noqa: E501
    if "lifetime" in body and f"{_lifetime_days(body['lifetime']) * DAY}s" != new["lifetime"]:
        raise values.precondition(
            "The lifetime of an issuance config cannot change; make a new config."
        )  # noqa: E501
    if "rotationWindowPercentage" in body:
        new["rotationWindowPercentage"] = _window(body["rotationWindowPercentage"])
    if "description" in body:
        new["description"] = str(body["description"])
    if "labels" in body:
        new["labels"] = common.labels_of(body)
    new["updateTime"] = values.stamp(call.now)
    await store.save(call.session, row, new, call.now)
    return await common.op_of(call, project, location, "update", new["name"], new)


async def issuer_delete(call: Call, caller: Caller, route: Route) -> dict[str, Any]:
    project, location, name = route.names
    values.check_prefix(caller.network_prefix, name)
    row = await store.must(
        call.session,
        SERVICE,
        project,
        ISSUERS,
        name,
        "certificate issuance config",
        location=location,
        lock=True,
    )  # noqa: E501
    full = row.body["name"]
    if await _used(call.session, "issuanceConfig", full):
        raise values.precondition(
            "A certificate uses this issuance config; remove it from the certificate first."
        )  # noqa: E501
    await store.remove(call.session, row)
    return await common.op_of(call, project, location, "delete", full, {})


ROUTES: Table = [
    ("GET", "projects/*/locations/*/dnsAuthorizations", auth_list),
    ("POST", "projects/*/locations/*/dnsAuthorizations", auth_create),
    ("GET", "projects/*/locations/*/dnsAuthorizations/*", auth_get),
    ("PATCH", "projects/*/locations/*/dnsAuthorizations/*", auth_patch),
    ("DELETE", "projects/*/locations/*/dnsAuthorizations/*", auth_delete),
    ("GET", "projects/*/locations/*/certificateIssuanceConfigs", issuer_list),
    ("POST", "projects/*/locations/*/certificateIssuanceConfigs", issuer_create),
    ("GET", "projects/*/locations/*/certificateIssuanceConfigs/*", issuer_get),
    ("PATCH", "projects/*/locations/*/certificateIssuanceConfigs/*", issuer_patch),
    ("DELETE", "projects/*/locations/*/certificateIssuanceConfigs/*", issuer_delete),
]
