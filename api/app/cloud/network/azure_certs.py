"""App Service certificate orders (`Microsoft.CertificateRegistration/certificateOrders`,
api-version 2024-11-01).

An order is a certificate for one host name in one of our DNS zones. Azure sells these, but here
our own authority (authority.py) issues it at once, so the order is "Issued" when the call answers.
The name must be in a zone this server answers for, which is the check of domain ownership here.

The lifetime is the server's NETWORK_CERTIFICATE_DAYS, so validityInYears is refused. Automatic
renewal is not run by a background job, so autoRenew must be off, and renew is a call the client
makes. Key Vault links are refused: the certificate is read from the order itself.
"""

import base64
import hashlib
import re
from collections.abc import Mapping
from datetime import UTC, datetime
from typing import Any

from cryptography import x509
from cryptography.hazmat.primitives.serialization import Encoding
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession
from starlette.responses import Response

from app.cloud import auth
from app.cloud.call import Call, Refused
from app.cloud.network import authority, dns_server
from app.cloud.network import azure_arm as arm
from app.cloud.network.settings_amazon import network_settings
from app.cloud.network.settings_azure import azure_network_settings
from app.cloud.network.tables_azure import AzureOrder

VERSION = "2024-11-01"
ORDER_TOP = frozenset({"location", "tags", "properties", "kind"})
KIND = "Microsoft.CertificateRegistration/certificateOrders"
PRODUCT = "StandardDomainValidatedSsl"
KEY_SIZE = 2048
CN = re.compile(r"CN=([^,=\s]{1,253})")
LABEL = r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?"
HOST = re.compile(rf"(?:\*\.)?(?:{LABEL}\.)+{LABEL}")
HOST_BAD = "distinguishedName is CN= and one ASCII host name, such as www.example.com."
PEM_BLOCK = re.compile(r"-----BEGIN CERTIFICATE-----.+?-----END CERTIFICATE-----", re.DOTALL)
READ_ONLY = frozenset(
    {
        "domainVerificationToken",
        "provisioningState",
        "status",
        "signedCertificate",
        "intermediate",
        "root",
        "serialNumber",
        "lastCertificateIssuanceTime",
        "expirationTime",
        "isPrivateKeyExternal",
        "appServiceCertificateNotRenewableReasons",
        "nextAutoRenewalTimeStamp",
        "contact",
    }
)
NOT_BUILT = "This call is not built on this server, so it is refused."
KEY_VAULT = "Key Vault links are not kept here; read the certificate from the order."
NO_CSR = "The key is made by this server, so a csr cannot be sent."
NO_YEARS = "The lifetime is set by NETWORK_CERTIFICATE_DAYS here, so validityInYears is refused."
NO_RENEW = "Automatic renewal is not run here, so send autoRenew false and renew by a call."
PRODUCT_ONLY = "Only the standard single-name product is issued here."
NOT_IN_ZONE = "Only a name in a DNS zone of this server can get a certificate here."
ZONE_OK = "The name is in a DNS zone of this server."
FULL = "This server already holds the most certificate orders it may hold."
ORDER_CALLS = frozenset({"reissue", "renew", "verifydomainownership", "retrievecertificateactions"})


async def run(call: Call, caller: auth.Caller, route: arm.Route, query: dict[str, str]) -> Response:
    """Answers one call on a certificate order, or on the subscription's validation."""
    arm.enabled("network_certificates_enabled")
    arm.check_version(query, frozenset({VERSION}))
    arm.check_scope(route)
    if route.subscription is None:
        raise arm.unknown_call()
    if route.rest and route.rest[0].lower() == "validatecertificateregistrationinformation":
        return await _validate(call)
    if not route.rest or route.rest[0].lower() != "certificateorders":
        raise Refused("NotSupported", NOT_BUILT, 400)
    rest = route.rest[1:]
    method = call.request.method
    if not rest:
        if method != "GET":
            raise arm.unknown_call()
        return await _list(call, caller, route, query)
    if len(rest) == 1:
        return await _order(call, caller, route, rest[0], method)
    return await _order_call(call, caller, route, rest, method)


async def _order_call(
    call: Call, caller: auth.Caller, route: arm.Route, rest: tuple[str, ...], method: str
) -> Response:
    """The calls under one order: its certificates, and the actions it takes."""
    name, action = rest[0], rest[1].lower()
    arm.may_use(caller, name)
    if action == "certificates":
        return await _certificates(call, route, name, rest[2:], method)
    if action in ("reissue", "renew") and method == "POST" and len(rest) == 2:
        return await _reissue(call, route, name)
    if action == "verifydomainownership" and method == "POST" and len(rest) == 2:
        row = await _row(call.session, route, name)
        if not await _zone_of(call.session, row.names[0] if row.names else ""):
            raise Refused("NotSupported", NOT_IN_ZONE, 400)
        return arm.empty(call, 204)
    if action == "retrievecertificateactions" and method == "POST" and len(rest) == 2:
        await _row(call.session, route, name)
        return arm.reply(call, [])
    raise Refused("NotSupported", NOT_BUILT, 400)


async def _certificates(
    call: Call, route: arm.Route, name: str, rest: tuple[str, ...], method: str
) -> Response:
    """Key Vault links: the list is empty, and a link is refused, since none is kept here."""
    await _row(call.session, route, name)
    if not rest and method == "GET":
        return arm.reply(call, arm.page(call, [], arm.parse_query(call)))
    if rest and method == "GET":
        raise arm.not_found("certificate")
    raise Refused("NotSupported", KEY_VAULT, 400)


async def _row(session: AsyncSession, route: arm.Route, name: str) -> AzureOrder:
    row = await session.get(AzureOrder, name.lower())
    if row is None or not arm.in_scope(row.subscription, row.resource_group, route):
        raise arm.not_found("certificate order")
    return row


def _body(row: AzureOrder) -> dict[str, Any]:
    rid = arm.resource_id(row.subscription, row.resource_group, KIND, row.name)
    props = dict(row.properties or {})
    return arm.envelope(KIND, rid, row.name, row.location, row.etag, props, row.tags)


async def _list(
    call: Call, caller: auth.Caller, route: arm.Route, query: dict[str, str]
) -> Response:
    sub, group = arm.list_scope(route)
    assert sub is not None, "run() checks the subscription before a list"
    stmt = (
        select(AzureOrder)
        .order_by(AzureOrder.key)
        .where(func.lower(AzureOrder.subscription) == sub)
    )
    if group is not None:
        stmt = stmt.where(func.lower(AzureOrder.resource_group) == group)
    rows = (await call.session.scalars(stmt)).all()
    items = [_body(row) for row in rows if caller.may_use_network(row.name)]
    return arm.reply(call, arm.page(call, items, query))


async def _order(
    call: Call, caller: auth.Caller, route: arm.Route, name: str, method: str
) -> Response:
    arm.check_name(name, arm.NAME, "certificate order")
    arm.may_use(caller, name)
    if method == "PUT":
        return await _put(call, route, name)
    if method == "PATCH":
        return await _patch(call, route, name)
    if method not in ("GET", "DELETE"):
        raise arm.unknown_call()
    row = await _row(call.session, route, name)
    if method == "GET":
        return arm.reply(call, _body(row))
    arm.condition(call.request.headers, row.etag)
    await call.session.delete(row)
    return arm.empty(call, 200)


async def _put(call: Call, route: arm.Route, name: str) -> Response:
    if route.group is None:
        raise arm.unknown_call()
    session = call.session
    body = arm.body_of(call, ORDER_TOP)
    location = arm.check_location(body)
    props = arm.properties_of(body)
    wanted = _request(props)
    row = await session.get(AzureOrder, name.lower())
    if row is not None and not arm.in_scope(row.subscription, row.resource_group, route):
        raise Refused("Conflict", "An order with this name already exists here.", 409)
    arm.condition(call.request.headers, row.etag if row is not None else None)
    if row is None:
        await _check_room(session)
        row = AzureOrder(
            key=name.lower(),
            name=name,
            subscription=route.subscription or "",
            resource_group=route.group,
            location=location,
            etag=arm.new_etag(),
            tags=arm.tags_of(body),
        )
        session.add(row)
        await _issue(call, row, wanted)
        await session.flush()
        return arm.reply(call, _body(row), 201, row.etag)
    row.tags = arm.tags_of(body)
    if row.names != [wanted["host"]]:
        await _issue(call, row, wanted)
    row.etag = arm.new_etag()
    await session.flush()
    return arm.reply(call, _body(row), 200, row.etag)


async def _patch(call: Call, route: arm.Route, name: str) -> Response:
    """PATCH changes the tags only, as for the other gateway and order calls."""
    row = await _row(call.session, route, name)
    arm.condition(call.request.headers, row.etag)
    body = arm.body_of(call)
    if set(body) - {"tags"}:
        raise Refused("NotSupported", "PATCH changes the tags only, so send tags.", 400)
    row.tags = arm.tags_of(body)
    row.etag = arm.new_etag()
    await call.session.flush()
    return arm.reply(call, _body(row), 200, row.etag)


async def _reissue(call: Call, route: arm.Route, name: str) -> Response:
    row = await _row(call.session, route, name)
    wanted = {"host": row.names[0] if row.names else "", "distinguished": f"CN={row.names[0]}"}
    await _issue(call, row, wanted)
    row.etag = arm.new_etag()
    await call.session.flush()
    return arm.empty(call, 204)


def _request(props: Mapping[str, Any]) -> dict[str, str]:
    """The order's request, checked: the product, the name, the key size, and no renewal or csr."""
    for key in props:
        if key in READ_ONLY or key == "distinguishedName":
            continue
        if key in ("productType", "keySize", "autoRenew", "csr", "certificates", "validityInYears"):
            continue
        raise Refused("NotSupported", f"{key} is not run on this server.", 400)
    if props.get("productType") != PRODUCT:
        raise Refused("NotSupported", PRODUCT_ONLY, 400)
    if props.get("validityInYears") is not None:
        raise Refused("NotSupported", NO_YEARS, 400)
    if props.get("keySize", KEY_SIZE) != KEY_SIZE:
        raise Refused("NotSupported", f"Only {KEY_SIZE}-bit keys are made here.", 400)
    if props.get("csr"):
        raise Refused("NotSupported", NO_CSR, 400)
    if props.get("autoRenew"):
        raise Refused("NotSupported", NO_RENEW, 400)
    if props.get("certificates"):
        raise Refused("NotSupported", KEY_VAULT, 400)
    match = CN.fullmatch(str(props.get("distinguishedName", "")))
    if match is None:
        raise Refused("InvalidRequestContent", "distinguishedName is CN= and one host name.", 400)
    host = match.group(1).lower().rstrip(".")
    # An ASCII name only: the certificate's DNS name cannot hold other text, and would fail later.
    if not HOST.fullmatch(host):
        raise Refused("InvalidRequestContent", HOST_BAD, 400)
    return {"host": host, "distinguished": f"CN={host}"}


async def _zone_of(session: AsyncSession, host: str) -> bool:
    """True when the host is in a zone this server answers for, the check of the owner's name."""
    full = host if host.endswith(".") else f"{host}."
    zones = await dns_server.zones(session)
    return any(full == zone.name or full.endswith(f".{zone.name}") for zone in zones)


async def _issue(call: Call, row: AzureOrder, wanted: Mapping[str, str]) -> None:
    """Issues the certificate for the host, and writes its details into the order."""
    host = wanted["host"]
    if not await _zone_of(call.session, host):
        raise Refused("NotSupported", NOT_IN_ZONE, 400)
    days = network_settings().network_certificate_days
    # The authority answers with the certificate and its chain, both as PEM text.
    certificate_pem, chain_pem = await authority.issue(call.session, [host], days)
    cert = x509.load_pem_x509_certificate(certificate_pem.encode())
    der = cert.public_bytes(Encoding.DER)
    serial = format(cert.serial_number, "X")
    not_after = cert.not_valid_after_utc
    chain = [_der_of(block) for block in PEM_BLOCK.findall(chain_pem)]
    props = {
        "distinguishedName": wanted["distinguished"],
        "productType": PRODUCT,
        "keySize": KEY_SIZE,
        "autoRenew": False,
        "status": "Issued",
        "provisioningState": "Succeeded",
        "serialNumber": serial,
        "expirationTime": _iso(not_after),
        "lastCertificateIssuanceTime": _iso(call.now),
        "signedCertificate": _details(der),
    }
    if chain:
        props["intermediate"] = _details(chain[0])
        props["root"] = _details(chain[-1])
    row.names = [host]
    row.serial = serial
    row.not_after = not_after
    row.properties = props


def _der_of(pem: str) -> bytes:
    return x509.load_pem_x509_certificate(pem.encode()).public_bytes(Encoding.DER)


def _details(der: bytes) -> dict[str, Any]:
    """Azure's certificate details of a DER certificate, read with cryptography."""
    cert = x509.load_der_x509_certificate(der)
    thumbprint = hashlib.sha1(der, usedforsecurity=False).hexdigest().upper()
    return {
        "version": cert.version.value + 1,
        "serialNumber": format(cert.serial_number, "X"),
        "thumbprint": thumbprint,
        "subject": cert.subject.rfc4514_string(),
        "notBefore": _iso(cert.not_valid_before_utc),
        "notAfter": _iso(cert.not_valid_after_utc),
        "signatureAlgorithm": cert.signature_algorithm_oid.dotted_string,
        "issuer": cert.issuer.rfc4514_string(),
        "rawData": base64.b64encode(der).decode(),
    }


def _iso(value: datetime) -> str:
    """A time in UTC, as Azure writes it. A naive time is taken as UTC already."""
    aware = value.replace(tzinfo=UTC) if value.tzinfo is None else value.astimezone(UTC)
    return aware.strftime("%Y-%m-%dT%H:%M:%SZ")


async def _validate(call: Call) -> Response:
    """The validation call: the body's name must be one this server can issue for. Azure sends it
    as a POST, so any other method is not a call on this server."""
    if call.request.method != "POST":
        raise arm.unknown_call()
    body = arm.body_of(call)
    wanted = _request(arm.properties_of(body))
    if not await _zone_of(call.session, wanted["host"]):
        raise Refused("NotSupported", NOT_IN_ZONE, 400)
    return arm.empty(call, 204)


async def _check_room(session: AsyncSession) -> None:
    limit = azure_network_settings().network_azure_order_limit
    count = await session.scalar(select(func.count()).select_from(AzureOrder))
    if (count or 0) >= limit:
        raise Refused("QuotaExceeded", FULL, 409)
