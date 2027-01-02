"""ACM certificates (`CertificateManager.<Operation>`, JSON protocol). Certificates are issued by
our authority (`authority.issue`) for the names a call gives, at once: the names are not checked
against DNS, so the validation the call asks for is reported as done and no record is needed.
Only the certificate and its chain are kept; ACM never shows a private key, so none is kept.

Not served: exports of a private key, email and DNS validation checks, certificate transparency
logs (only `DISABLED` is accepted), private certificate authorities, and ACME endpoints of Amazon's
own.
"""

import re
import uuid
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime, timedelta
from typing import Any

from cryptography import x509
from cryptography.hazmat.primitives import serialization
from sqlalchemy import func, select

from app.cloud.call import Refused
from app.cloud.network import authority
from app.cloud.network.amazon_common import (
    Ask,
    clean_text,
    items_after,
    may_use,
    net,
    off,
    page_after,
    page_token,
)
from app.cloud.network.tables_amazon import NetworkCertificate

SERVICE = "acm"
MAX_CERTIFICATES = 100
MAX_NAMES = 100
IDEMPOTENT_HOURS = 1
DOMAIN = re.compile(r"(?:\*\.)?(?:[a-z0-9_](?:[a-z0-9_-]{0,61}[a-z0-9_])?\.)+[a-z][a-z0-9-]{0,61}")
ARN = re.compile(r"arn:aws:acm:[a-z0-9-]+:\d{12}:certificate/([0-9a-f-]{36})")
REFUSED: dict[str, str] = {
    "ExportCertificate": "Export of a private key is not served: the key stays with the authority.",
    "ResendValidationEmail": "Validation is not checked here: a certificate is issued at once.",
    "ListCertificateDomainValidations": "Domain validation records are not served: none is needed.",
    "GetAccountConfiguration": "Account configuration is not served here.",
    "PutAccountConfiguration": "Account configuration is not served here.",
    "GetInventoryConfiguration": "Inventory is not served here.",
    "PutInventoryConfiguration": "Inventory is not served here.",
    "GetInventoryInsights": "Inventory is not served here.",
    "ListInventoryFindings": "Inventory is not served here.",
    "ListInventoryRelatedResources": "Inventory is not served here.",
    "ListInventoryUsages": "Inventory is not served here.",
    "SearchInventory": "Inventory is not served here.",
    "UpdateInventoryConfiguration": "Inventory is not served here.",
    "SearchCertificates": "Certificate search is not served here: use ListCertificates.",
}
Answer = tuple[int, dict[str, Any] | None]
Handler = Callable[[Ask], Awaitable[Answer]]


def _bad(message: str, code: str = "ValidationException") -> Refused:
    return Refused(code, message, 400)


def _epoch(when: datetime | None) -> float | None:
    return when.timestamp() if when is not None else None


def _serial(value: int) -> str:
    text = format(value, "x").rjust(2, "0")
    if len(text) % 2:
        text = "0" + text
    return ":".join(text[i : i + 2] for i in range(0, len(text), 2))


def _domain(value: object, label: str) -> str:
    name = clean_text(value, label, 253, low=1)
    if DOMAIN.fullmatch(name) is None:
        raise _bad(f"{label} is not a valid domain name.")
    return name


def _names(params: dict[str, Any]) -> list[str]:
    first = _domain(params.get("DomainName"), "DomainName")
    extra = params.get("SubjectAlternativeNames") or []
    if not isinstance(extra, list) or len(extra) + 1 > MAX_NAMES:
        raise _bad(f"A certificate holds at most {MAX_NAMES} names.")
    names = [first]
    for value in extra:
        name = _domain(value, "SubjectAlternativeNames")
        if name not in names:
            names.append(name)
    return names


def _options(raw: object) -> None:
    if raw in (None, {}):
        return
    if not isinstance(raw, dict) or set(raw) - {"CertificateTransparencyLoggingPreference"}:
        raise off("Only the transparency logging option is read here.")
    if raw.get("CertificateTransparencyLoggingPreference", "DISABLED") != "DISABLED":
        raise off("Certificate transparency logs are not written here: use DISABLED.")


def _tags(raw: object) -> dict[str, str]:
    if raw is None:
        return {}
    if not isinstance(raw, list) or len(raw) > 50:
        raise _bad("Tags must be a list of at most 50 tags.")
    tags: dict[str, str] = {}
    for item in raw:
        if not isinstance(item, dict):
            raise _bad("A tag is a Key and a Value.")
        tags[clean_text(item.get("Key"), "Key", 128, low=1)] = clean_text(
            item.get("Value", ""), "Value", 256
        )
    return tags


def _tag_list(tags: dict[str, str]) -> list[dict[str, str]]:
    return [{"Key": key, "Value": value} for key, value in tags.items()]


def _arn(ask: Ask, kind: str) -> str:
    settings = ask.settings
    return f"arn:aws:acm:{settings.cloud_region}:{settings.cloud_account_id}:certificate/{kind}"


def _summary(row: NetworkCertificate) -> dict[str, Any]:
    return {
        "CertificateArn": row.arn,
        "DomainName": row.domain,
        "SubjectAlternativeNameSummaries": row.names,
        "Status": "ISSUED",
        "Type": row.kind,
        "KeyAlgorithm": "RSA_2048",
        "NotBefore": _epoch(row.not_before),
        "NotAfter": _epoch(row.not_after),
        "CreatedAt": _epoch(row.created_at),
        "IssuedAt": _epoch(row.created_at),
        "InUse": False,
        "Exported": False,
    }


def _detail(row: NetworkCertificate) -> dict[str, Any]:
    body = _summary(row)
    body.update(
        {
            "SubjectAlternativeNames": row.names,
            "DomainValidationOptions": [
                {
                    "DomainName": name,
                    "ValidationDomain": name,
                    "ValidationStatus": "SUCCESS",
                    "ValidationMethod": "DNS",
                }
                for name in row.names
            ],
            "Serial": row.serial,
            "Subject": f"CN={row.domain}",
            "Issuer": "CN=Local Authority",
            "SignatureAlgorithm": "SHA256WITHRSA",
            "InUseBy": [],
            "RenewalEligibility": "INELIGIBLE",
            "Options": {"CertificateTransparencyLoggingPreference": row.transparency},
        }
    )
    return body


async def _get(ask: Ask, arn: str, lock: bool = False) -> NetworkCertificate:
    query = select(NetworkCertificate).where(NetworkCertificate.arn == arn)
    if lock:
        query = query.with_for_update()
    row = await ask.session.scalar(query)
    if row is None or not may_use(ask.caller, row.domain):
        raise Refused("ResourceNotFoundException", "Certificate not found.", 400)
    return row


def _parse(pem: str) -> x509.Certificate:
    try:
        return x509.load_pem_x509_certificate(pem.encode())
    except ValueError:
        raise _bad("The certificate is not a PEM certificate.") from None


def _not_after(cert: x509.Certificate) -> datetime:
    return getattr(cert, "not_valid_after_utc", None) or cert.not_valid_after.replace(tzinfo=UTC)


def _not_before(cert: x509.Certificate) -> datetime:
    return getattr(cert, "not_valid_before_utc", None) or cert.not_valid_before.replace(tzinfo=UTC)


async def _issue(
    ask: Ask,
    names: list[str],
    kind: str,
    transparency: str,
    tags: dict[str, str],
    token: str | None,
) -> str:
    days = net().network_certificate_days
    certificate_pem, chain_pem = await authority.issue(ask.session, names, days)
    cert = _parse(certificate_pem)
    arn = _arn(ask, str(uuid.uuid4()))
    row = NetworkCertificate(
        arn=arn,
        domain=names[0],
        names=names,
        kind=kind,
        certificate_pem=certificate_pem,
        chain_pem=chain_pem,
        serial=_serial(cert.serial_number),
        not_before=_not_before(cert),
        not_after=_not_after(cert),
        transparency=transparency,
        idempotency=token,
        tags=tags,
        created_at=ask.now,
    )
    ask.session.add(row)
    return arn


async def request_certificate(ask: Ask) -> Answer:
    params = ask.params
    for key in (
        "CertificateAuthorityArn",
        "ManagedBy",
        "KeyAlgorithm",
        "RootHierarchyType",
        "CertificateUsage",
    ):
        if params.get(key) not in (
            None,
            "",
            "RSA_2048",
            "AMAZON_ISSUED",
            "CERTIFICATE_UNSPECIFIED",
        ):
            raise off(f"{key} values other than the defaults are not served here.")
    _options(params.get("Options"))
    names = _names(params)
    token = clean_text(params.get("IdempotencyToken", ""), "IdempotencyToken", 32) or None
    if token is not None:
        since = ask.now - timedelta(hours=IDEMPOTENT_HOURS)
        earlier = await ask.session.scalar(
            select(NetworkCertificate).where(
                NetworkCertificate.idempotency == token, NetworkCertificate.created_at > since
            )
        )
        if earlier is not None:
            if earlier.names != names:
                raise Refused(
                    "IdempotentParameterMismatchException",
                    "The same token was used with other names.",
                    400,
                )
            return 200, {"CertificateArn": earlier.arn}
    count = int(await ask.session.scalar(select(func.count()).select_from(NetworkCertificate)) or 0)
    if count >= MAX_CERTIFICATES:
        raise Refused(
            "LimitExceededException", "The certificate limit of this server is reached.", 400
        )
    arn = await _issue(ask, names, "AMAZON_ISSUED", "DISABLED", _tags(params.get("Tags")), token)
    return 200, {"CertificateArn": arn}


async def describe_certificate(ask: Ask) -> Answer:
    row = await _get(ask, ask.params.get("CertificateArn", ""))
    return 200, {"Certificate": _detail(row)}


async def get_certificate(ask: Ask) -> Answer:
    row = await _get(ask, ask.params.get("CertificateArn", ""))
    return 200, {"Certificate": row.certificate_pem, "CertificateChain": row.chain_pem}


async def list_certificates(ask: Ask) -> Answer:
    includes = ask.params.get("Includes") or {}
    if any(key != "keyTypes" for key in includes):
        raise off("Only the key type filter of Includes is served here.")
    statuses = ask.params.get("CertificateStatuses") or ["ISSUED"]
    raw_max = str(ask.params.get("MaxItems", 100))
    if not raw_max.isdigit() or not 1 <= int(raw_max) <= 1000:
        raise _bad("MaxItems must be from 1 to 1000.")
    limit = int(raw_max)
    rows = (
        await ask.session.scalars(select(NetworkCertificate).order_by(NetworkCertificate.arn))
    ).all()
    visible = [row for row in rows if may_use(ask.caller, row.domain)]
    if "ISSUED" not in statuses:
        visible = []
    if includes.get("keyTypes") and "RSA_2048" not in includes["keyTypes"]:
        visible = []
    after = (
        page_after(ask, ask.params["NextToken"], ("acm",)) if ask.params.get("NextToken") else ""
    )
    page, more = items_after(visible, lambda r: r.arn, after, limit)
    body: dict[str, Any] = {"CertificateSummaryList": [_summary(row) for row in page]}
    if more is not None:
        body["NextToken"] = page_token(ask, ("acm",), more)
    return 200, body


async def delete_certificate(ask: Ask) -> Answer:
    row = await _get(ask, ask.params.get("CertificateArn", ""), lock=True)
    await ask.session.delete(row)
    return 200, None


async def renew_certificate(ask: Ask) -> Answer:
    """Issues a new certificate for the same names under the same ARN, as ACM renews one."""
    row = await _get(ask, ask.params.get("CertificateArn", ""), lock=True)
    if row.kind != "AMAZON_ISSUED":
        raise off("An imported certificate is renewed by its owner, not here.")
    certificate_pem, chain_pem = await authority.issue(
        ask.session, list(row.names), net().network_certificate_days
    )
    _fill(row, certificate_pem, chain_pem)
    return 200, None


def _fill(row: NetworkCertificate, certificate_pem: str, chain_pem: str) -> None:
    cert = _parse(certificate_pem)
    row.certificate_pem = certificate_pem
    row.chain_pem = chain_pem
    row.serial = _serial(cert.serial_number)
    row.not_before = _not_before(cert)
    row.not_after = _not_after(cert)


async def update_options(ask: Ask) -> Answer:
    row = await _get(ask, ask.params.get("CertificateArn", ""), lock=True)
    _options(ask.params.get("Options"))
    row.transparency = "DISABLED"
    return 200, None


async def import_certificate(ask: Ask) -> Answer:
    params = ask.params
    if params.get("CertificateArn"):
        raise off("Re-importing over an existing certificate is not served here: import a new one.")
    certificate_pem = clean_text(params.get("Certificate", ""), "Certificate", 32768, low=1)
    key_pem = clean_text(params.get("PrivateKey", ""), "PrivateKey", 32768, low=1)
    cert = _parse(certificate_pem)
    try:
        key = serialization.load_pem_private_key(key_pem.encode(), password=None)
    except (ValueError, TypeError):
        raise _bad("The private key is not a PEM key without a password.") from None
    same = cert.public_key().public_bytes(
        serialization.Encoding.DER, serialization.PublicFormat.SubjectPublicKeyInfo
    )
    held = key.public_key().public_bytes(
        serialization.Encoding.DER, serialization.PublicFormat.SubjectPublicKeyInfo
    )
    if same != held:
        raise _bad("The private key does not match the certificate.")
    chain = clean_text(params.get("CertificateChain", ""), "CertificateChain", 65536)
    names = _names_of(cert)
    count = int(await ask.session.scalar(select(func.count()).select_from(NetworkCertificate)) or 0)
    if count >= MAX_CERTIFICATES:
        raise Refused(
            "LimitExceededException", "The certificate limit of this server is reached.", 400
        )
    arn = _arn(ask, str(uuid.uuid4()))
    ask.session.add(
        NetworkCertificate(
            arn=arn,
            domain=names[0],
            names=names,
            kind="IMPORTED",
            certificate_pem=certificate_pem,
            chain_pem=chain,
            serial=_serial(cert.serial_number),
            not_before=_not_before(cert),
            not_after=_not_after(cert),
            transparency="DISABLED",
            idempotency=None,
            tags=_tags(params.get("Tags")),
            created_at=ask.now,
        )
    )
    return 200, {"CertificateArn": arn}


def _names_of(cert: x509.Certificate) -> list[str]:
    try:
        found = cert.extensions.get_extension_for_class(x509.SubjectAlternativeName).value
        names = [str(name).lower() for name in found.get_values_for_type(x509.DNSName)]
    except x509.ExtensionNotFound:
        names = []
    common = cert.subject.get_attributes_for_oid(x509.NameOID.COMMON_NAME)
    if common and str(common[0].value).lower() not in names:
        names.insert(0, str(common[0].value).lower())
    if not names:
        raise _bad("The certificate names no domain.")
    return names


async def _tag_row(ask: Ask, arn: str, lock: bool) -> NetworkCertificate:
    if ARN.fullmatch(arn) is None:
        raise off("Tags are served for certificates only.")
    return await _get(ask, arn, lock=lock)


async def add_tags(ask: Ask) -> Answer:
    row = await _tag_row(
        ask, ask.params.get("CertificateArn", ask.params.get("ResourceArn", "")), True
    )
    row.tags = {**dict(row.tags or {}), **_tags(ask.params.get("Tags"))}
    return 200, None


async def remove_tags(ask: Ask) -> Answer:
    row = await _tag_row(
        ask, ask.params.get("CertificateArn", ask.params.get("ResourceArn", "")), True
    )
    keys = {item.get("Key") for item in ask.params.get("Tags") or [] if isinstance(item, dict)}
    keys |= set(ask.params.get("TagKeys") or [])
    row.tags = {k: v for k, v in dict(row.tags or {}).items() if k not in keys}
    return 200, None


async def list_tags(ask: Ask) -> Answer:
    arn = ask.params.get("CertificateArn", ask.params.get("ResourceArn", ""))
    row = await _tag_row(ask, arn, False)
    return 200, {"Tags": _tag_list(dict(row.tags or {}))}


HANDLERS: dict[str, Handler] = {
    "RequestCertificate": request_certificate,
    "DescribeCertificate": describe_certificate,
    "GetCertificate": get_certificate,
    "ListCertificates": list_certificates,
    "DeleteCertificate": delete_certificate,
    "RenewCertificate": renew_certificate,
    "UpdateCertificateOptions": update_options,
    "ImportCertificate": import_certificate,
    "AddTagsToCertificate": add_tags,
    "RemoveTagsFromCertificate": remove_tags,
    "ListTagsForCertificate": list_tags,
    "TagResource": add_tags,
    "UntagResource": remove_tags,
    "ListTagsForResource": list_tags,
}
