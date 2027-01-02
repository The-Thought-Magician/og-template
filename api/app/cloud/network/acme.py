"""Certificates from an ACME server (RFC 8555), used when its https address is set.

One order per call: an account on the server, one order for the names, each name proved with
an `http-01` or a `dns-01` challenge, then the CSR is sent and the chain is downloaded.
Answers to challenges are kept in `ANSWERS`: the proxy serves the http-01 token from it, and
the DNS server serves the dns-01 TXT value from it. Both run in this one process, so the
answers are kept in memory and last only until the order ends.

Every request is a JWS signed with the account key (ES256, P-256). The key is given in
PEM by the caller, who keeps it; `new_account_key()` makes one.
"""

from __future__ import annotations

import asyncio
import base64
import hashlib
import json
import re
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from typing import Any

import httpx
from cryptography import x509
from cryptography.exceptions import UnsupportedAlgorithm
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.asymmetric.utils import decode_dss_signature

from app.cloud.network.settings_acme import AcmeSettings

JOSE = "application/jose+json"
BAD_NONCE = "urn:ietf:params:acme:error:badNonce"
CHAIN = "application/pem-certificate-chain"
MAX_NAMES = 100
MAX_DOCUMENT = 1_000_000
MAX_POLLS = 30
CERT = re.compile(r"-----BEGIN CERTIFICATE-----.*?-----END CERTIFICATE-----\n?", re.S)
TOKEN = re.compile(r"^[A-Za-z0-9_-]{1,256}$")
NAME = re.compile(r"^(?=.{1,253}$)([a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]{2,63}$")
DONE_AUTHZ = frozenset({"valid"})
FAILED_AUTHZ = frozenset({"invalid", "deactivated", "expired", "revoked"})
READY_ORDER = frozenset({"ready", "valid"})
FAILED_ORDER = frozenset({"invalid"})

Sleep = Callable[[float], Awaitable[None]]


class AcmeError(Exception):
    """A refusal or failure, with a plain sentence the owner can read."""


@dataclass
class Answers:
    """Challenge answers waiting for the server to check them. Keyed by token for http-01 and
    by the full record name for dns-01."""

    http: dict[str, str] = field(default_factory=dict)
    dns: dict[str, list[str]] = field(default_factory=dict)

    def http_answer(self, token: str) -> str | None:
        return self.http.get(token)

    def dns_values(self, name: str) -> list[str]:
        return list(self.dns.get(name.lower(), []))

    async def publish(self, kind: str, name: str, token: str, value: str) -> None:
        if kind == "http-01":
            self.http[token] = value
        else:
            self.dns.setdefault(name.lower(), []).append(value)

    async def remove(self, kind: str, name: str, token: str, value: str) -> None:
        if kind == "http-01":
            self.http.pop(token, None)
            return
        left = [v for v in self.dns.get(name.lower(), []) if v != value]
        if left:
            self.dns[name.lower()] = left
        else:
            # An empty list would stay in memory for every name ever proved.
            self.dns.pop(name.lower(), None)


ANSWERS = Answers()


@dataclass
class Issued:
    cert_pem: str
    chain_pem: str
    key_pem: str


@dataclass
class Session:
    http: httpx.AsyncClient
    key: ec.EllipticCurvePrivateKey
    directory: dict[str, str]
    sleep: Sleep
    poll_seconds: float
    account: str | None = None
    nonce: str | None = None


def _b64(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def new_account_key() -> str:
    key = ec.generate_private_key(ec.SECP256R1())
    pem = key.private_bytes(
        serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()
    )
    return pem.decode("ascii")


def load_account_key(pem: str) -> ec.EllipticCurvePrivateKey:
    try:
        key = serialization.load_pem_private_key(pem.encode("ascii"), None)
    except (ValueError, TypeError, UnicodeError, UnsupportedAlgorithm) as error:
        raise AcmeError("The account key is not a readable PEM key.") from error
    if not isinstance(key, ec.EllipticCurvePrivateKey) or not isinstance(key.curve, ec.SECP256R1):
        raise AcmeError("The account key must be an ECDSA P-256 key.")
    return key


def _jwk(key: ec.EllipticCurvePrivateKey) -> dict[str, str]:
    nums = key.public_key().public_numbers()
    return {
        "crv": "P-256",
        "kty": "EC",
        "x": _b64(nums.x.to_bytes(32, "big")),
        "y": _b64(nums.y.to_bytes(32, "big")),
    }


def thumbprint(key: ec.EllipticCurvePrivateKey) -> str:
    canonical = json.dumps(_jwk(key), sort_keys=True, separators=(",", ":"))
    return _b64(hashlib.sha256(canonical.encode("ascii")).digest())


def _sign(
    key: ec.EllipticCurvePrivateKey, protected: dict[str, Any], payload: dict[str, Any] | None
) -> dict[str, str]:
    head = _b64(json.dumps(protected, separators=(",", ":")).encode("ascii"))
    body = (
        "" if payload is None else _b64(json.dumps(payload, separators=(",", ":")).encode("ascii"))
    )
    der = key.sign(f"{head}.{body}".encode("ascii"), ec.ECDSA(hashes.SHA256()))
    r, s = decode_dss_signature(der)
    signature = _b64(r.to_bytes(32, "big") + s.to_bytes(32, "big"))
    return {"protected": head, "payload": body, "signature": signature}


def _check_name(name: str) -> str:
    if "*" in name:
        raise AcmeError("Wildcard names are not built yet for ACME.")
    if not NAME.match(name):
        raise AcmeError("A name is not a plain lowercase host name.")
    return name


def _json(response: httpx.Response) -> dict[str, Any]:
    """A JSON object from the server, or a plain refusal when it is not one."""
    try:
        doc = response.json()
    except ValueError as error:
        raise AcmeError("The ACME server sent a document that is not JSON.") from error
    if not isinstance(doc, dict):
        raise AcmeError("The ACME server sent a document that is not a JSON object.")
    return doc


def _problem(response: httpx.Response) -> AcmeError:
    try:
        doc = response.json()
    except ValueError:
        doc = None
    detail = str(doc.get("detail", ""))[:300] if isinstance(doc, dict) else ""
    return AcmeError(
        f"The ACME server refused the request ({response.status_code}). {detail}".strip()
    )


def _bad_nonce(response: httpx.Response) -> bool:
    try:
        doc = response.json()
    except ValueError:
        return False
    return isinstance(doc, dict) and doc.get("type") == BAD_NONCE


async def _nonce(s: Session) -> str:
    if s.nonce:
        nonce, s.nonce = s.nonce, None
        return nonce
    return _replay(await s.http.head(s.directory["newNonce"]))


def _replay(response: httpx.Response) -> str:
    nonce = response.headers.get("Replay-Nonce")
    if not nonce:
        raise AcmeError("The ACME server sent no nonce.")
    return nonce


async def _post(
    s: Session, url: str, payload: dict[str, Any] | None, accept: str | None = None
) -> httpx.Response:
    response = await _send(s, url, payload, accept)
    if response.status_code == 400 and _bad_nonce(response):
        # The server may refuse a nonce it has already seen; its reply has a fresh one, so one
        # retry.
        response = await _send(s, url, payload, accept)
    if response.status_code >= 400:
        raise _problem(response)
    if len(response.content) > MAX_DOCUMENT:
        raise AcmeError("The ACME server sent a document that is too large.")
    return response


async def _send(
    s: Session, url: str, payload: dict[str, Any] | None, accept: str | None
) -> httpx.Response:
    protected: dict[str, Any] = {"alg": "ES256", "nonce": await _nonce(s), "url": url}
    if s.account:
        protected["kid"] = s.account
    else:
        protected["jwk"] = _jwk(s.key)
    headers = {"Content-Type": JOSE}
    if accept:
        headers["Accept"] = accept
    response = await s.http.post(
        url, content=json.dumps(_sign(s.key, protected, payload)), headers=headers
    )
    if response.headers.get("Replay-Nonce"):
        s.nonce = response.headers["Replay-Nonce"]
    return response


async def directory(http: httpx.AsyncClient, url: str) -> dict[str, str]:
    if not url.startswith("https://"):
        raise AcmeError("The ACME address must start with https://.")
    response = await http.get(url)
    if response.status_code != 200:
        raise AcmeError("The ACME directory could not be read.")
    doc = _json(response)
    for key in ("newNonce", "newAccount", "newOrder"):
        if not isinstance(doc.get(key), str):
            raise AcmeError(f"The ACME directory has no {key} address.")
    return doc


async def _register(s: Session, email: str | None) -> None:
    payload: dict[str, Any] = {"termsOfServiceAgreed": True}
    if email:
        payload["contact"] = [f"mailto:{email}"]
    response = await _post(s, s.directory["newAccount"], payload)
    account = response.headers.get("Location")
    if not account:
        raise AcmeError("The ACME server gave no account address.")
    s.account = account


async def _wait(
    s: Session, url: str, done: frozenset[str], failed: frozenset[str]
) -> dict[str, Any]:
    for _ in range(MAX_POLLS):
        doc = _json(await _post(s, url, None))
        if doc.get("status") in done:
            return doc
        if doc.get("status") in failed:
            raise AcmeError(
                f"The ACME server did not accept the order: {str(doc.get('error', ''))[:300]}"
            )
        await s.sleep(s.poll_seconds)
    raise AcmeError("The ACME server did not finish in time.")


def _answer_for(
    kind: str, name: str, token: str, key: ec.EllipticCurvePrivateKey
) -> tuple[str, str]:
    key_auth = f"{token}.{thumbprint(key)}"
    if kind == "http-01":
        return name, key_auth
    return f"_acme-challenge.{name}", _b64(hashlib.sha256(key_auth.encode("ascii")).digest())


async def _prove(s: Session, url: str, kind: str, answers: Answers, wanted: frozenset[str]) -> None:
    authz = _json(await _post(s, url, None))
    if authz.get("status") in DONE_AUTHZ:
        return
    identifier = authz.get("identifier")
    value = identifier.get("value") if isinstance(identifier, dict) else None
    # Only a name this order asked for may get an answer published for it.
    if not isinstance(value, str) or value not in wanted:
        raise AcmeError("The ACME server named a host that this order did not ask for.")
    if authz.get("status") in FAILED_AUTHZ:
        raise AcmeError(f"The ACME server did not accept the name {value}.")
    name = _check_name(value)
    offered = authz.get("challenges")
    challenge = (
        next((c for c in offered if isinstance(c, dict) and c.get("type") == kind), None)
        if isinstance(offered, list)
        else None
    )
    if challenge is None:
        raise AcmeError(f"The ACME server offers no {kind} challenge for {name}.")
    token, challenge_url = challenge.get("token"), challenge.get("url")
    if not isinstance(token, str) or not TOKEN.match(token) or not isinstance(challenge_url, str):
        raise AcmeError(f"The ACME server sent a {kind} challenge for {name} that cannot be used.")
    record, answer = _answer_for(kind, name, token, s.key)
    await answers.publish(kind, record, token, answer)
    try:
        await _post(s, challenge_url, {})
        await _wait(s, url, DONE_AUTHZ, FAILED_AUTHZ)
    finally:
        await answers.remove(kind, record, token, answer)


def _csr_and_key(names: list[str]) -> tuple[bytes, str]:
    """A new key for the certificate, and the CSR (DER) that asks for the names."""
    leaf = ec.generate_private_key(ec.SECP256R1())
    san = x509.SubjectAlternativeName([x509.DNSName(n) for n in names])
    csr = (
        x509.CertificateSigningRequestBuilder()
        .subject_name(x509.Name([]))
        .add_extension(san, critical=False)
    )
    signed = csr.sign(leaf, hashes.SHA256())
    key_pem = leaf.private_bytes(
        serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()
    )
    return signed.public_bytes(serialization.Encoding.DER), key_pem.decode("ascii")


async def issue(
    http: httpx.AsyncClient,
    settings: AcmeSettings,
    account_key_pem: str,
    names: list[str],
    *,
    answers: Answers = ANSWERS,
    sleep: Sleep = asyncio.sleep,
) -> Issued:
    """Get a certificate for `names` from the ACME server at `settings.network_acme_directory`.
    The CA sets the lifetime, so the days setting of our own authority does not apply here."""
    if not settings.network_acme_directory:
        raise AcmeError("No ACME address is set, so the certificate comes from our own authority.")
    if not names or len(names) > MAX_NAMES:
        raise AcmeError(f"Give between 1 and {MAX_NAMES} names.")
    names = [_check_name(n) for n in names]
    kind = settings.network_acme_challenge
    doc = await directory(http, settings.network_acme_directory)
    s = Session(
        http, load_account_key(account_key_pem), doc, sleep, settings.network_acme_poll_seconds
    )
    await _register(s, settings.network_acme_email)
    created = await _post(
        s, doc["newOrder"], {"identifiers": [{"type": "dns", "value": n} for n in names]}
    )
    order_url = created.headers.get("Location")
    if not order_url:
        raise AcmeError("The ACME server gave no order address.")
    order = _json(created)
    authorizations = order.get("authorizations", [])
    if not isinstance(authorizations, list) or len(authorizations) > len(names):
        raise AcmeError("The ACME server sent more authorizations than there are names.")
    wanted = frozenset(names)
    for authz_url in authorizations:
        await _prove(s, authz_url, kind, answers, wanted)
    order = await _wait(s, order_url, READY_ORDER, FAILED_ORDER)
    csr_der, key_pem = _csr_and_key(names)
    finalize = order.get("finalize")
    if not isinstance(finalize, str):
        raise AcmeError("The ACME server gave no finalize address.")
    await _post(s, finalize, {"csr": _b64(csr_der)})
    order = await _wait(s, order_url, frozenset({"valid"}), FAILED_ORDER)
    certificate_url = order.get("certificate")
    if not isinstance(certificate_url, str):
        raise AcmeError("The ACME server gave no certificate address.")
    pem = (await _post(s, certificate_url, None, accept=CHAIN)).text
    blocks = CERT.findall(pem)
    if not blocks:
        raise AcmeError("The ACME server sent no certificate.")
    return Issued(cert_pem=blocks[0], chain_pem="".join(blocks[1:]), key_pem=key_pem)
