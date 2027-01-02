"""Compute SSL certificates (`sslCertificates`), which the HTTPS target proxies use. A self-managed
certificate is a PEM pair that the machine checks before it keeps it. A managed one is issued by
our own authority for its domains, at once; Google's managed certificates wait for a DNS or HTTP
check that this machine does not need, as the authority issues the certificate directly."""

import re
from typing import Any

from cryptography import x509

from app.cloud.auth import Caller
from app.cloud.call import Call
from app.cloud.network import authority
from app.cloud.network import google_compute as compute
from app.cloud.network import google_path as paths
from app.cloud.network import google_pem as pem
from app.cloud.network import google_values as values
from app.cloud.network.google_values import not_built
from app.cloud.network.settings_google import google_network_settings

MAX_DOMAINS = 100
DOMAIN = re.compile(r"^(\*\.)?([a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]{2,63}$")


def _sans(certificate: x509.Certificate) -> list[str]:
    try:
        found = certificate.extensions.get_extension_for_class(x509.SubjectAlternativeName)
    except x509.ExtensionNotFound:
        return []
    return [str(name) for name in found.value.get_values_for_type(x509.DNSName)]


def domains_of(body: dict[str, Any]) -> list[str]:
    """The domains of a managed certificate, checked as DNS names."""
    domains = body.get("domains", [])
    if not isinstance(domains, list) or not domains or len(domains) > MAX_DOMAINS:
        raise values.invalid(f"A managed certificate needs 1 to {MAX_DOMAINS} domains.")
    clean = [str(item).lower() for item in domains]
    if any(not DOMAIN.match(item) for item in clean):
        raise values.invalid("A domain must be a DNS name, such as example.com or *.example.com.")
    return clean


async def _build(
    call: Call, caller: Caller, project: str, where: str, body: dict[str, Any]
) -> dict[str, Any]:
    values.refused_field(body)
    kind = body.get("type") or ("SELF_MANAGED" if "certificate" in body else "MANAGED")
    if kind == "SELF_MANAGED":
        return _self_managed(call, body)
    if kind == "MANAGED":
        return await _managed(call, body)
    raise not_built("Only SELF_MANAGED and MANAGED certificates are run here.")


def _self_managed(call: Call, body: dict[str, Any]) -> dict[str, Any]:
    block = body.get("selfManaged") or {}
    certificate = str(block.get("certificate", body.get("certificate", "")))
    key = str(block.get("privateKey", body.get("privateKey", "")))
    if not certificate or not key:
        raise values.invalid(
            "A self-managed certificate needs its certificate and its private key."
        )
    parsed, not_after = pem.check_pair(certificate, key)
    del call
    return {
        "type": "SELF_MANAGED",
        "certificate": pem.pem_of(parsed),
        "expireTime": values.stamp(not_after.replace(tzinfo=None)),
        "subjectAlternativeNames": _sans(parsed),
        "description": str(body.get("description", "")),
        compute.SECRET: key,
    }


async def _managed(call: Call, body: dict[str, Any]) -> dict[str, Any]:
    domains = domains_of(body.get("managed") or body)
    days = google_network_settings().google_network_certificate_days
    certificate_pem, chain_pem = await authority.issue(call.session, domains, days)
    # The authority keeps its keys, so a managed certificate has none here, and the proxy cannot
    # serve it yet; it is listed with its chain, as Google lists it.
    return {
        "type": "MANAGED",
        "certificate": certificate_pem + chain_pem,
        "expireTime": values.stamp(pem.leaf_expiry(certificate_pem)),
        "subjectAlternativeNames": domains,
        "managed": {"status": "ACTIVE", "domains": domains},
        "description": str(body.get("description", "")),
    }


SSL = compute.Kind("sslCertificates", "SslCertificate", _build)
# Google has no change call for a certificate: it is made, read and deleted, never patched.
ROUTES: paths.Table = [route for route in compute.family(SSL) if route[0] not in ("PATCH", "PUT")]
