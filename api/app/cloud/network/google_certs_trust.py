"""Certificate Manager's trust configs, run here as follows.

A trust config holds trust stores: trust anchors and intermediate CAs, each a PEM certificate that
must be a CA. It really acts in one place. When NETWORK_ACME_TRUST_CONFIG names a trust config, the
ACME client checks the https certificate of the ACME directory against that config's anchors and
intermediates only, and not against the CA list of the machine. An intermediate is accepted as an
anchor (partial chain), so a directory that sends its chain is checked to the same trust.

Refused: allowlisted certificates, SPIFFE trust stores, and mutual TLS on balancers, because the
proxy serves plain HTTP only and no client certificate is asked for."""

import ssl
from typing import Any

from cryptography import x509
from cryptography.hazmat.primitives import serialization
from sqlalchemy.ext.asyncio import AsyncSession

from app.cloud.auth import Caller
from app.cloud.call import Call
from app.cloud.network import acme
from app.cloud.network import google_certs_common as common
from app.cloud.network import google_store as store
from app.cloud.network import google_values as values
from app.cloud.network.google_certs_common import SERVICE, TRUSTS
from app.cloud.network.google_path import Route, Table
from app.cloud.network.settings_acme import acme_settings

MAX_STORES = 10
MAX_CERTS = 10
TRUST_NAME = "trustConfigs"


def _pem_of(item: Any, kind: str) -> str:
    """One certificate of a trust store, checked as a PEM CA certificate and written back in the
    one form we keep."""
    text = str(item.get("pemCertificate", "")) if isinstance(item, dict) else ""
    try:
        cert = x509.load_pem_x509_certificate(text.encode("ascii"))
    except (ValueError, UnicodeError) as error:
        raise values.invalid(f"A {kind} must be a PEM certificate.") from error
    try:
        basic = cert.extensions.get_extension_for_class(x509.BasicConstraints).value
    except x509.ExtensionNotFound:
        basic = None
    if basic is None or not basic.ca:
        raise values.invalid(f"A {kind} must be a CA certificate.")
    return cert.public_bytes(serialization.Encoding.PEM).decode("ascii")


def _stores(body: dict[str, Any]) -> list[dict[str, list[str]]]:
    """The trust stores of a document, each with its anchors and intermediates as PEM text."""
    if body.get("allowlistedCertificates"):
        raise values.not_built("Allowlisted certificates are not run here; use trust anchors.")
    if body.get("spiffeTrustStores"):
        raise values.not_built("SPIFFE trust stores are not run here.")
    stores = body.get("trustStores", [])
    if not isinstance(stores, list) or not 1 <= len(stores) <= MAX_STORES:
        raise values.invalid(f"A trust config needs 1 to {MAX_STORES} trust stores.")
    out = []
    for item in stores:
        anchors = item.get("trustAnchors", []) if isinstance(item, dict) else []
        inter = item.get("intermediateCas", []) if isinstance(item, dict) else []
        if not isinstance(anchors, list) or not isinstance(inter, list):
            raise values.invalid("trustAnchors and intermediateCas must be lists.")
        if len(anchors) + len(inter) > MAX_CERTS or not anchors:
            raise values.invalid(
                "A trust store needs at least one trust anchor and at most "
                f"{MAX_CERTS} certificates."
            )
        out.append({
            "trustAnchors": [{"pemCertificate": _pem_of(a, "trust anchor")} for a in anchors],
            "intermediateCas": [{"pemCertificate": _pem_of(i, "intermediate CA")} for i in inter],
        })  # fmt: skip
    return out


def _doc(project: str, location: str, name: str, body: dict[str, Any], now: Any) -> dict[str, Any]:
    stamped = values.stamp(now)
    return {
        "name": common.full_name(project, location, TRUSTS, name),
        "description": str(body.get("description", "")),
        "labels": common.labels_of(body),
        "trustStores": _stores(body),
        "createTime": stamped,
        "updateTime": stamped,
    }


def _full_name_parts(full: str) -> tuple[str, str, str]:
    parts = full.split("/")
    if (
        len(parts) != 6
        or parts[0] != "projects"
        or parts[2] != "locations"
        or parts[4] != TRUST_NAME
    ):
        raise acme.AcmeError(
            f"NETWORK_ACME_TRUST_CONFIG must be projects/P/locations/L/{TRUST_NAME}/N."
        )
    return parts[1], parts[3], parts[5]


async def anchors_pem(session: AsyncSession, full: str) -> list[str]:
    """The PEM of every anchor and intermediate of the named trust config, for the ACME client."""
    project, location, name = _full_name_parts(full)
    row = await store.find(session, SERVICE, project, TRUSTS, name, location=location)
    if row is None:
        raise acme.AcmeError("The trust config named in NETWORK_ACME_TRUST_CONFIG does not exist.")
    pems: list[str] = []
    for item in row.body.get("trustStores", []):
        for kind in ("trustAnchors", "intermediateCas"):
            pems.extend(entry["pemCertificate"] for entry in item.get(kind, []))
    return pems


def acme_context(pems: list[str]) -> ssl.SSLContext:
    """An SSL context that trusts only these certificates, with partial chains allowed."""
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    context.verify_mode = ssl.CERT_REQUIRED
    context.check_hostname = True
    context.load_verify_locations(cadata="".join(pems))
    context.verify_flags |= ssl.VERIFY_X509_PARTIAL_CHAIN
    return context


async def trust_context(session: AsyncSession, full: str | None) -> ssl.SSLContext | bool:
    """The verification of the ACME client: the named trust config's, or True for the machine's
    own CA list when NETWORK_ACME_TRUST_CONFIG (`full`) is not set."""
    if not full:
        return True
    return acme_context(await anchors_pem(session, full))


# --- Handlers -------------------------------------------------------------------------------


async def trust_list(call: Call, caller: Caller, route: Route) -> dict[str, Any]:
    return await common.listing_of(call, caller, route, TRUSTS, "trustConfigs", None)


async def trust_create(call: Call, caller: Caller, route: Route) -> dict[str, Any]:
    project, location = route.names
    name = common.id_of(call, "trustConfigId", "trust config")
    values.check_prefix(caller.network_prefix, name)
    doc = _doc(project, location, name, common.json_of(call), call.now)
    await store.create(
        call.session,
        SERVICE,
        project,
        TRUSTS,
        name,
        doc,
        call.now,
        kind="trust config",
        location=location,
    )  # noqa: E501
    return await common.op_of(call, project, location, "create", doc["name"], doc)


async def trust_get(call: Call, caller: Caller, route: Route) -> dict[str, Any]:
    project, location, name = route.names
    values.check_prefix(caller.network_prefix, name)
    row = await store.must(
        call.session, SERVICE, project, TRUSTS, name, "trust config", location=location
    )  # noqa: E501
    return dict(row.body)


async def trust_patch(call: Call, caller: Caller, route: Route) -> dict[str, Any]:
    project, location, name = route.names
    values.check_prefix(caller.network_prefix, name)
    body = common.json_of(call)
    if body.get("allowlistedCertificates") or body.get("spiffeTrustStores"):
        raise values.not_built("Allowlisted certificates and SPIFFE trust stores are not run here.")
    row = await store.must(
        call.session, SERVICE, project, TRUSTS, name, "trust config", location=location, lock=True
    )  # noqa: E501
    new = dict(row.body)
    if "trustStores" in body:
        new["trustStores"] = _stores(body)
    if "description" in body:
        new["description"] = str(body["description"])
    if "labels" in body:
        new["labels"] = common.labels_of(body)
    new["updateTime"] = values.stamp(call.now)
    await store.save(call.session, row, new, call.now)
    return await common.op_of(call, project, location, "update", new["name"], new)


async def trust_delete(call: Call, caller: Caller, route: Route) -> dict[str, Any]:
    project, location, name = route.names
    values.check_prefix(caller.network_prefix, name)
    row = await store.must(
        call.session, SERVICE, project, TRUSTS, name, "trust config", location=location, lock=True
    )  # noqa: E501
    full = row.body["name"]
    if acme_settings().network_acme_trust_config == full:
        raise values.precondition(
            "NETWORK_ACME_TRUST_CONFIG names this trust config; clear it first."
        )
    await store.remove(call.session, row)
    return await common.op_of(call, project, location, "delete", full, {})


ROUTES: Table = [
    ("GET", "projects/*/locations/*/trustConfigs", trust_list),
    ("POST", "projects/*/locations/*/trustConfigs", trust_create),
    ("GET", "projects/*/locations/*/trustConfigs/*", trust_get),
    ("PATCH", "projects/*/locations/*/trustConfigs/*", trust_patch),
    ("DELETE", "projects/*/locations/*/trustConfigs/*", trust_delete),
]
