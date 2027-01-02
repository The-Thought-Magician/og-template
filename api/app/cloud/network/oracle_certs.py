"""Certificates Management's certificates, as Oracle's calls shape them. A certificate is either
issued by this server's own authority (ISSUED_BY_INTERNAL_CA) or imported with its unencrypted
private key (IMPORTED). The private key is kept encrypted with the server's key and is never sent
back. The authority is the shared one (authority.py), and it signs the names given, for the days
the call asks, up to the limit of the settings.

Built: one version per certificate, names as DNS subject alternative names, import with a check that
the key matches the certificate. Not built, and refused with a sentence: certificate authorities,
their bundles and associations, revocation, version-level deletion, renewal by a new configuration,
rules, ACME issuance, and key or signature choices (the server picks them). A deletion is only
marked as pending, and cancelling it puts the certificate back, because no job removes the rows."""

from datetime import UTC, datetime
from typing import Any

from cryptography import x509
from cryptography.hazmat.primitives import serialization
from sqlalchemy import select
from starlette.responses import Response

from app.cloud import auth
from app.cloud.network import authority
from app.cloud.network import oracle_common as common
from app.cloud.network.oracle_common import NAME
from app.cloud.network.settings_oracle import oracle_network_settings
from app.cloud.network.tables_oracle import NetworkOracleCertificate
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

SWITCH = ("oracle_network_certificates_enabled", "ORACLE_NETWORK_CERTIFICATES_ENABLED")
OUR_AUTHORITY = "ocid1.certificateauthority.oc1..localauthority"
ISSUED = "ISSUED_BY_INTERNAL_CA"
IMPORTED = "IMPORTED"
PROFILES = frozenset({None, "TLS_SERVER_OR_CLIENT"})
MAX_NAMES = 100
Doc = dict[str, Any]


def _days(config: Doc) -> int:
    """The days a certificate lasts, from its validity; the setting's default when not given."""
    validity = config.get("validity")
    if validity is None:
        return oracle_network_settings().oracle_network_certificate_days
    if not isinstance(validity, dict):
        raise invalid("The validity must be an object.")
    if validity.get("timeOfValidityNotBefore") is not None:
        raise common.not_built("A start time of validity")
    until = _when(validity.get("timeOfValidityNotAfter"))
    days = (until - datetime.now(UTC)).days
    if not 1 <= days <= 397:
        raise invalid("The certificate must last from 1 to 397 days.")
    return days


def _when(value: object) -> datetime:
    if not isinstance(value, str):
        raise invalid("A time must be an RFC 3339 text.")
    try:
        found = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        raise invalid("A time must be an RFC 3339 text.") from None
    return found if found.tzinfo else found.replace(tzinfo=UTC)


def _names(subject: Any, alternatives: Any) -> list[str]:
    """The names a certificate covers: its common name first, then the DNS alternatives."""
    if not isinstance(subject, dict) or not isinstance(subject.get("commonName"), str):
        raise invalid("The subject needs a commonName.")
    names = [subject["commonName"]]
    for item in alternatives or []:
        if not isinstance(item, dict) or item.get("type") != "DNS":
            raise common.not_built("Subject alternative names other than DNS")
        names.append(str(item.get("value", "")))
    if len(names) > MAX_NAMES or not all(names):
        raise invalid(f"A certificate covers at most {MAX_NAMES} names, none of them empty.")
    return names


def _name(body: Doc) -> str:
    """A certificate's name is sent as `name`, unlike the display names of the other resources."""
    value = text_of(body, "name", required=True) or ""
    if not NAME.fullmatch(value):
        raise invalid("The name must start with a letter or a digit and hold no spaces.")
    return value


def _box(req: Req) -> Any:
    return auth.box(auth.server_secret(req.call.settings))


def _version_doc(cert: x509.Certificate, name: str) -> Doc:
    return {
        "versionNumber": 1,
        "versionName": name,
        "serialNumber": format(cert.serial_number, "x"),
        "timeOfValidityNotBefore": cert.not_valid_before_utc.strftime("%Y-%m-%dT%H:%M:%SZ"),
        "timeOfValidityNotAfter": cert.not_valid_after_utc.strftime("%Y-%m-%dT%H:%M:%SZ"),
        "certificatePem": cert.public_bytes(serialization.Encoding.PEM).decode(),
        "stage": "CURRENT",
    }


def _load(cert_pem: str, key_pem: str) -> tuple[x509.Certificate, bytes]:
    """Checks that the certificate and the key belong together, and returns them."""
    try:
        cert = x509.load_pem_x509_certificate(cert_pem.encode())
        key = serialization.load_pem_private_key(key_pem.encode(), password=None)
    except (ValueError, TypeError):
        raise invalid(
            "The certificate or its private key is not a PEM this server reads."
        ) from None
    public = serialization.PublicFormat.SubjectPublicKeyInfo
    encoding = serialization.Encoding.DER
    if key.public_key().public_bytes(encoding, public) != cert.public_key().public_bytes(
        encoding, public
    ):
        raise invalid("The private key does not belong to the certificate.")
    return cert, key_pem.encode()


def _issued_doc(req: Req, cert_id: str, body: Doc, config: Doc, cert: x509.Certificate) -> Doc:
    common.refuse_fields(config, ("keyAlgorithm", "signatureAlgorithm"), "Key choices")
    profile = config.get("certificateProfileType")
    if profile not in PROFILES:
        raise common.not_built(f"The {profile} profile")
    return _doc(req, cert_id, body, ISSUED, cert, config.get("versionName") or body["name"])


def _doc(req: Req, cert_id: str, body: Doc, kind: str, cert: x509.Certificate, version: str) -> Doc:
    freeform, defined = tags_of(body)
    return {
        "id": cert_id,
        "name": body["name"],
        "description": body.get("description") or "",
        "compartmentId": body["compartmentId"],
        "configType": kind,
        "issuerCertificateAuthorityId": OUR_AUTHORITY if kind == ISSUED else None,
        "certificateRules": [],
        "subject": {"commonName": cert.subject.rfc4514_string()},
        "currentVersion": _version_doc(cert, version),
        "lifecycleState": "ACTIVE",
        "lifecycleDetails": "",
        "timeCreated": stamp(req.now),
        "timeOfDeletion": None,
        "freeformTags": freeform,
        "definedTags": defined,
        "systemTags": {},
    }


def _encrypted(req: Req, key_pem: bytes) -> Doc:
    token = _box(req).encrypt(key_pem).decode()
    return {"key": token}


async def _refuse_taken(req: Req, name: str, own: str) -> None:
    """A second certificate of this name in the tenancy is refused; the certificate's own row is
    not counted, so a rename to the same name is allowed."""
    existing = await req.session.execute(
        select(NetworkOracleCertificate.id).where(
            NetworkOracleCertificate.tenancy == req.scope,
            NetworkOracleCertificate.name == name,
            NetworkOracleCertificate.id != own,
        )
    )
    if existing.first() is not None:
        raise conflict("A certificate with this name already exists.")


async def create_certificate(req: Req) -> Response:
    common.switched_on(*SWITCH)
    body = req.body
    name = _name(body)
    common.refuse_outside(req.who, name)
    text_of(body, "compartmentId", required=True)
    common.refuse_fields(body, ("certificateRules",), "Certificate rules")
    config = body.get("certificateConfig")
    if not isinstance(config, dict):
        raise invalid("A certificateConfig is needed.")
    kind = config.get("configType")
    await _refuse_taken(req, name, "")
    cert_id = new_id("certificate")
    if kind == ISSUED:
        cert_pem, key_pem = await _issue(req, cert_id, config)
        cert, key = _load(cert_pem, key_pem)
        doc = _issued_doc(req, cert_id, body, config, cert)
    elif kind == IMPORTED:
        cert, key = _imported(config)
        doc = _doc(req, cert_id, body, IMPORTED, cert, config.get("versionName") or name)
    else:
        raise common.not_built(f"The {kind} configuration")
    req.session.add(
        NetworkOracleCertificate(
            id=cert_id,
            tenancy=req.scope,
            name=name,
            doc=doc,
            secret=_encrypted(req, key),
        )
    )
    await req.session.flush()
    return reply(req, 200, doc)


async def _issue(req: Req, cert_id: str, config: Doc) -> tuple[str, str]:
    """Asks the shared authority for a certificate of the names, for the days the call asks."""
    if config.get("issuerCertificateAuthorityId") != OUR_AUTHORITY:
        raise invalid("The issuer is not this server's authority, which is the only one here.")
    names = _names(config.get("subject"), config.get("subjectAlternativeNames"))
    days = _days(config)
    # The keyed form: an Oracle certificate is returned with its private key, as Oracle does.
    cert_pem, key_pem, _chain = await authority.issue_keyed(req.session, names, days)
    return cert_pem, key_pem


def _imported(config: Doc) -> tuple[x509.Certificate, bytes]:
    common.refuse_fields(
        config,
        ("privateKeyPemPassphrase", "certChainPem"),
        "Encrypted keys and chains of certificates",
    )
    cert_pem, key_pem = config.get("certificatePem"), config.get("privateKeyPem")
    if not isinstance(cert_pem, str) or not isinstance(key_pem, str):
        raise invalid("An imported certificate needs certificatePem and privateKeyPem.")
    return _load(cert_pem, key_pem)


async def _row(req: Req, cert_id: str, *, lock: bool = False) -> Any:
    if lock:
        return await common.find_locked(
            req.session, NetworkOracleCertificate, req.scope, cert_id, req.who
        )
    return await common.find(req.session, NetworkOracleCertificate, req.scope, cert_id, req.who)


async def get_certificate(req: Req) -> Response:
    common.switched_on(*SWITCH)
    row = await _row(req, req.args["certificateId"])
    return reply(req, 200, row.doc)


async def list_certificates(req: Req) -> Response:
    common.switched_on(*SWITCH)
    refuse_sorting(req)
    rows = await req.session.execute(
        select(NetworkOracleCertificate).where(NetworkOracleCertificate.tenancy == req.scope)
    )
    found = [
        row for row in rows.scalars() if _matches(req, row.doc) and common.may(req.who, row.name)
    ]
    shown, headers = common.page_of(req, found, lambda row: row.id)
    return reply(req, 200, [row.doc for row in shown], headers)


def _matches(req: Req, doc: Doc) -> bool:
    for query, field in (("name", "name"), ("compartmentId", "compartmentId")):
        if query in req.query and doc.get(field) != req.query[query]:
            return False
    state = req.query.get("lifecycleState")
    return state is None or doc.get("lifecycleState") == state


async def update_certificate(req: Req) -> Response:
    common.switched_on(*SWITCH)
    row = await _row(req, req.args["certificateId"], lock=True)
    body = req.body
    common.refuse_fields(
        body, ("certificateConfig", "certificateRules"), "Renewing a certificate and its rules"
    )
    doc = dict(row.doc)
    if "name" in body:
        doc["name"] = _name(body)
        common.refuse_outside(req.who, doc["name"])
        await _refuse_taken(req, str(doc["name"]), row.id)
        row.name = str(doc["name"])
    if "description" in body:
        doc["description"] = str(body.get("description") or "")
    if "freeformTags" in body or "definedTags" in body:
        doc["freeformTags"], doc["definedTags"] = tags_of(body)
    row.doc = doc
    return reply(req, 200, doc)


async def change_certificate_compartment(req: Req) -> Response:
    common.switched_on(*SWITCH)
    row = await _row(req, req.args["certificateId"], lock=True)
    doc = dict(row.doc)
    doc["compartmentId"] = text_of(req.body, "compartmentId", required=True)
    row.doc = doc
    return reply(req, 204)


async def schedule_deletion(req: Req) -> Response:
    common.switched_on(*SWITCH)
    row = await _row(req, req.args["certificateId"], lock=True)
    doc = dict(row.doc)
    when = req.body.get("timeOfDeletion")
    doc["timeOfDeletion"] = None if when is None else stamp(_when(when))
    doc["lifecycleState"] = "PENDING_DELETION"
    row.doc = doc
    return reply(req, 200, doc)


async def cancel_deletion(req: Req) -> Response:
    common.switched_on(*SWITCH)
    row = await _row(req, req.args["certificateId"], lock=True)
    doc = dict(row.doc)
    if doc["lifecycleState"] != "PENDING_DELETION":
        raise conflict("This certificate is not pending deletion.")
    doc["lifecycleState"] = "ACTIVE"
    doc["timeOfDeletion"] = None
    row.doc = doc
    return reply(req, 200, doc)


async def list_versions(req: Req) -> Response:
    common.switched_on(*SWITCH)
    row = await _row(req, req.args["certificateId"])
    return reply(req, 200, [row.doc["currentVersion"]])


async def get_version(req: Req) -> Response:
    common.switched_on(*SWITCH)
    row = await _row(req, req.args["certificateId"])
    if req.args["versionNumber"] != "1":
        raise not_found()
    return reply(req, 200, row.doc["currentVersion"])
