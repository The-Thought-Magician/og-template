"""Set-up of the Google network tests that go through the HTTP door: the owner's key made in the
test, the four switches turned on, the tokens each service's client sends, and the leaf and CA
certificates the certificate tests need. No cloud is called and no key here is a real one."""

import base64
import json
from collections.abc import AsyncIterator, Iterator
from datetime import UTC, datetime, timedelta
from typing import Any

import httpx
import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec, padding, rsa
from cryptography.x509.oid import NameOID
from fastapi import FastAPI

from app import config
from app.cloud import keys
from app.cloud.network.settings_google import google_network_settings

DNS_AUD = "https://dns.googleapis.com/"
COMPUTE_AUD = "https://compute.googleapis.com/"
GATEWAY_AUD = "https://apigateway.googleapis.com/"
CERT_AUD = "https://certificatemanager.googleapis.com/"
DNS = "/dns/v1/projects/p1/managedZones"
COMPUTE = "/compute/v1/projects"
GATEWAY = "/v1/projects/p1/locations/global"
CERTS = "/v1/projects/p1/locations/global"
BASE_COMPUTE = "https://www.googleapis.com/compute/v1/projects/p1"
ZONE = "us-central1-a"
SWITCHES = (
    "GOOGLE_NETWORK_DNS_ENABLED",
    "GOOGLE_NETWORK_BALANCERS_ENABLED",
    "GOOGLE_NETWORK_GATEWAYS_ENABLED",
    "GOOGLE_NETWORK_CERTIFICATES_ENABLED",
)


def _b64(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


def self_signed(file: dict[str, Any], audience: str, issued: datetime, life: int = 600) -> str:
    """A JWT made the way the official client makes one, from the key file."""
    private = serialization.load_pem_private_key(file["private_key"].encode(), None)
    assert isinstance(private, rsa.RSAPrivateKey)
    email = file["client_email"]
    head = {"alg": "RS256", "kid": file["private_key_id"], "typ": "JWT"}
    when = int(issued.timestamp())
    claims = {"iss": email, "sub": email, "aud": audience, "iat": when, "exp": when + life}
    data = ".".join(_b64(json.dumps(part).encode()) for part in (head, claims))
    signature = private.sign(data.encode(), padding.PKCS1v15(), hashes.SHA256())
    return f"{data}.{_b64(signature)}"


def _key() -> ec.EllipticCurvePrivateKey:
    return ec.generate_private_key(ec.SECP256R1())


def _name(common: str) -> x509.Name:
    return x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, common)])


def leaf_pair(host: str) -> tuple[str, str]:
    """A self-signed certificate for one host, and its own key, both as PEM text."""
    key = _key()
    now = datetime.now(UTC)
    cert = (
        x509.CertificateBuilder()
        .subject_name(_name(host))
        .issuer_name(_name(host))
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - timedelta(days=1))
        .not_valid_after(now + timedelta(days=30))
        .add_extension(x509.SubjectAlternativeName([x509.DNSName(host)]), critical=False)
        .sign(key, hashes.SHA256())
    )
    key_pem = key.private_bytes(
        serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()
    ).decode("ascii")
    return cert.public_bytes(serialization.Encoding.PEM).decode("ascii"), key_pem


def ca_pem(common: str) -> str:
    key = _key()
    now = datetime.now(UTC)
    cert = (
        x509.CertificateBuilder()
        .subject_name(_name(common))
        .issuer_name(_name(common))
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - timedelta(days=1))
        .not_valid_after(now + timedelta(days=30))
        .add_extension(x509.BasicConstraints(ca=True, path_length=None), critical=True)
        .sign(key, hashes.SHA256())
    )
    return cert.public_bytes(serialization.Encoding.PEM).decode("ascii")


def openapi_contents() -> str:
    document = {
        "swagger": "2.0",
        "basePath": "/v1/",
        "paths": {"/pets/{id}": {"get": {"x-google-backend": {"address": "https://8.8.8.8/api"}}}},
    }
    return base64.b64encode(json.dumps(document).encode()).decode()


class Google:
    """The owner's key, sending each call with a token for the service it is for."""

    def __init__(self, http: httpx.AsyncClient, file: dict[str, Any]) -> None:
        self.http = http
        self.file = file

    async def send(
        self,
        audience: str,
        method: str,
        path: str,
        body: Any = None,
        params: dict[str, Any] | None = None,
        host: str | None = None,
    ) -> httpx.Response:
        token = self_signed(self.file, audience, datetime.now(UTC))
        # A Host that names the API keeps a shared address (such as an operations list) with it.
        headers = {"Authorization": f"Bearer {token}"} | ({"host": host} if host else {})
        return await self.http.request(method, path, json=body, params=params, headers=headers)


@pytest.fixture
def switches(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    for name in SWITCHES:
        monkeypatch.setenv(name, "true")
    google_network_settings.cache_clear()
    yield
    google_network_settings.cache_clear()


@pytest.fixture
async def google(
    cloud: FastAPI, cloud_settings: config.Settings, switches: None
) -> AsyncIterator[Google]:
    async with cloud.state.sessions.begin() as session:
        text = await keys.make_google(session, cloud_settings, "", network="")
    client = httpx.AsyncClient(transport=httpx.ASGITransport(cloud), base_url="http://test")
    async with client:
        yield Google(client, json.loads(text))


# --- Cloud DNS ------------------------------------------------------------------------------
