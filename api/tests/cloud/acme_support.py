"""The fake ACME server and its helpers, shared by the ACME client tests and the tests of its
wiring into the certificate calls. The fake checks each request's JWS, so a wrong signing fails."""

import base64
import datetime as dt
import json
from typing import Any

import httpx
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.asymmetric.utils import encode_dss_signature
from cryptography.x509.oid import NameOID

from app.cloud.network import acme
from app.cloud.network.settings_acme import AcmeSettings

DIR = "https://ca.test/directory"
NAMES = ["app.example.com", "www.example.com"]


def _unb64(text: str) -> bytes:
    return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))


def _cert_pem(cn: str) -> str:
    key = ec.generate_private_key(ec.SECP256R1())
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, cn)])
    now = dt.datetime(2027, 1, 1, tzinfo=dt.UTC)
    cert = (
        x509.CertificateBuilder()
        .subject_name(name)
        .issuer_name(name)
        .public_key(key.public_key())
        .serial_number(7)
        .not_valid_before(now)
        .not_valid_after(now + dt.timedelta(days=90))
        .sign(key, hashes.SHA256())
    )
    return cert.public_bytes(serialization.Encoding.PEM).decode("ascii")


def token_for(name: str, kind: str) -> str:
    """A challenge token. RFC 8555 section 8.3 allows only the base64url alphabet, so no dots."""
    return f"tok-{name.replace('.', '-')}-{kind}"


def _settings(**over: Any) -> AcmeSettings:
    base = {"network_acme_directory": DIR, "network_acme_poll_seconds": 0.0}
    return AcmeSettings(**(base | over))


class FakeCA:
    """A small ACME server. `authz` and `order` pick the outcome; `offer` lists the challenges."""

    def __init__(
        self,
        *,
        offer: tuple[str, ...] = ("http-01", "dns-01"),
        authz: str = "valid",
        order: str = "ok",
        cert: bool = True,
        nonces: bool = True,
    ) -> None:
        self.offer, self.authz, self.order, self.cert_on, self.nonces_on = (
            offer,
            authz,
            order,
            cert,
            nonces,
        )
        self.nonces: set[str] = set()
        self.counter = 0
        self.keys: dict[str, ec.EllipticCurvePublicKey] = {}
        self.contact: list[str] | None = None
        self.challenged: set[str] = set()
        self.seen: dict[str, str | None] = {}
        self.csr_names: list[str] = []
        self.finalized = False
        self.cert_accept: str | None = None

    def transport(self) -> httpx.MockTransport:
        return httpx.MockTransport(self.handle)

    def _nonce(self) -> dict[str, str]:
        if not self.nonces_on:
            return {}
        self.counter += 1
        nonce = f"nonce-{self.counter}"
        self.nonces.add(nonce)
        return {"Replay-Nonce": nonce}

    def _problem(self, status: int, kind: str, detail: str) -> httpx.Response:
        body = {"type": f"urn:ietf:params:acme:error:{kind}", "detail": detail}
        return httpx.Response(status, json=body, headers=self._nonce())

    def _verify(
        self, protected: dict[str, Any], doc: dict[str, Any]
    ) -> ec.EllipticCurvePublicKey | None:
        if "jwk" in protected:
            nums = ec.EllipticCurvePublicNumbers(
                int.from_bytes(_unb64(protected["jwk"]["x"]), "big"),
                int.from_bytes(_unb64(protected["jwk"]["y"]), "big"),
                ec.SECP256R1(),
            )
            key = nums.public_key()
        else:
            key = self.keys.get(protected.get("kid", ""))
        if key is None:
            return None
        raw = _unb64(doc["signature"])
        der = encode_dss_signature(int.from_bytes(raw[:32], "big"), int.from_bytes(raw[32:], "big"))
        key.verify(
            der, f"{doc['protected']}.{doc['payload']}".encode("ascii"), ec.ECDSA(hashes.SHA256())
        )
        return key

    def handle(self, request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if request.method == "GET" and path == "/directory":
            base = "https://ca.test"
            return httpx.Response(
                200,
                json={
                    "newNonce": f"{base}/nonce",
                    "newAccount": f"{base}/acct",
                    "newOrder": f"{base}/order",
                },
            )
        if path == "/nonce":
            return httpx.Response(200, headers=self._nonce())
        return self._signed(path, request)

    def _signed(self, path: str, request: httpx.Request) -> httpx.Response:
        doc = json.loads(request.content)
        protected = json.loads(_unb64(doc["protected"]))
        if protected.get("nonce") not in self.nonces:
            return self._problem(400, "badNonce", "The nonce was not issued or was used before.")
        self.nonces.discard(protected["nonce"])
        key = self._verify(protected, doc)
        if key is None:
            return self._problem(401, "accountDoesNotExist", "No such account.")
        payload = json.loads(_unb64(doc["payload"])) if doc["payload"] else None
        if "jwk" in protected:
            self.keys["https://ca.test/acct/1"] = key
        return self._route(path, protected, payload, request)

    def _route(
        self, path: str, protected: dict[str, Any], payload: Any, request: httpx.Request
    ) -> httpx.Response:
        if path == "/acct":
            if payload and payload.get("contact"):
                self.contact = payload["contact"]
            return httpx.Response(
                201,
                json={"status": "valid"},
                headers=self._nonce() | {"Location": "https://ca.test/acct/1"},
            )
        if path == "/order":
            idents = [i["value"] for i in payload["identifiers"]]
            self.names = idents
            urls = [f"https://ca.test/authz/{n}" for n in idents]
            body = {
                "status": "pending",
                "authorizations": urls,
                "finalize": "https://ca.test/order/1/finalize",
            }
            return httpx.Response(
                201, json=body, headers=self._nonce() | {"Location": "https://ca.test/order/1"}
            )
        if path.startswith("/authz/"):
            name = path.split("/")[-1]
            status = self.authz if name in self.challenged else "pending"
            challenges = [
                {"type": t, "url": f"https://ca.test/chal/{name}/{t}", "token": token_for(name, t)}
                for t in self.offer
            ]
            body = {
                "identifier": {"type": "dns", "value": name},
                "status": status,
                "challenges": challenges,
            }
            return httpx.Response(200, json=body, headers=self._nonce())
        if path.startswith("/chal/"):
            _, _, name, kind = path.split("/")
            self._check_answer(name, kind, protected)
            self.challenged.add(name)
            return httpx.Response(200, json={"status": "processing"}, headers=self._nonce())
        if path == "/order/1":
            status = (
                "invalid" if self.order == "invalid" else ("valid" if self.finalized else "ready")
            )
            body: dict[str, Any] = {
                "status": status,
                "finalize": "https://ca.test/order/1/finalize",
            }
            if status == "invalid":
                body["error"] = {
                    "type": "urn:ietf:params:acme:error:rejectedIdentifier",
                    "detail": "no",
                }
            if status == "valid":
                body["certificate"] = "https://ca.test/cert/1"
            return httpx.Response(200, json=body, headers=self._nonce())
        if path == "/order/1/finalize":
            csr = x509.load_der_x509_csr(_unb64(payload["csr"]))
            self.csr_names = csr.extensions.get_extension_for_class(
                x509.SubjectAlternativeName
            ).value.get_values_for_type(x509.DNSName)
            self.finalized = True
            return httpx.Response(200, json={"status": "processing"}, headers=self._nonce())
        if path == "/cert/1":
            self.cert_accept = request.headers.get("Accept")
            body_text = _cert_pem("app.example.com") + (
                _cert_pem("Intermediate") if self.cert_on else ""
            )
            return httpx.Response(
                200, text=body_text, headers=self._nonce() | {"Content-Type": acme.CHAIN}
            )
        return self._problem(404, "malformed", "No such path.")

    def _check_answer(self, name: str, kind: str, protected: dict[str, Any]) -> None:
        jwk = self.keys.get(protected.get("kid", ""))
        token = token_for(name, kind)
        if kind == "http-01":
            self.seen[name] = acme.ANSWERS.http_answer(token)
        else:
            values = acme.ANSWERS.dns_values(f"_acme-challenge.{name}")
            self.seen[name] = values[0] if values else None
        assert jwk is not None


async def _nosleep(_seconds: float) -> None:
    return None
