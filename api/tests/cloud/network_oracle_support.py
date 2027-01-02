"""Set-up of the Oracle network tests that go through the HTTP door: keys made in the test (one may
use every name of its tenancy, one only the names that start with `app-`, one belongs to another
tenancy), the switches of the four services, and the bodies the official client sends. No cloud is
called and no key here is a real one. Calls are signed by the helper of topics_oracle_support, which
signs PATCH as well."""

from collections.abc import AsyncIterator, Iterator
from datetime import UTC, datetime, timedelta
from typing import Any

import httpx
import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.x509.oid import NameOID
from fastapi import FastAPI

from app.cloud.network import authority
from app.cloud.network.settings_oracle import oracle_network_settings

from .conftest import SECRET
from .secrets_support import rsa_pair, store_key
from .topics_oracle_support import COMPARTMENT, KEY, LIMITED, Api

OTHER_KEY = (
    "ocid1.tenancy.oc1..otherone/ocid1.user.oc1..ddd/"
    "aa:bb:cc:dd:ee:ff:00:11:22:33:44:55:66:77:88:99"
)
OTHER_COMPARTMENT = "ocid1.compartment.oc1..other"
GATEWAYS = "/20190501/gateways"
DEPLOYMENTS = "/20190501/deployments"
WORK = "/20190501/workRequests"
BALANCERS = "/20170115/loadBalancers"
BALANCER_WORK = "/20170115/loadBalancerWorkRequests"
ZONES = "/20180115/zones"
CERTS = "/20210224/certificates"
SWITCHES = (
    "ORACLE_NETWORK_GATEWAYS_ENABLED",
    "ORACLE_NETWORK_BALANCERS_ENABLED",
    "ORACLE_NETWORK_DNS_ENABLED",
    "ORACLE_NETWORK_CERTIFICATES_ENABLED",
)
LOCAL_TARGETS = "ORACLE_NETWORK_LOCAL_TARGETS"


def set_switches(monkeypatch: pytest.MonkeyPatch, *, on: bool, local: bool = False) -> None:
    """Turns the four services on or off, and loopback and private targets on or off."""
    for name in SWITCHES:
        if on:
            monkeypatch.setenv(name, "true")
        else:
            monkeypatch.delenv(name, raising=False)
    if local:
        monkeypatch.setenv(LOCAL_TARGETS, "true")
    else:
        monkeypatch.delenv(LOCAL_TARGETS, raising=False)
    oracle_network_settings.cache_clear()


@pytest.fixture
def switched(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """Every service on, with loopback and private targets allowed."""
    set_switches(monkeypatch, on=True, local=True)
    yield
    oracle_network_settings.cache_clear()


@pytest.fixture
def switched_public(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """Every service on, with public targets only, as a server that is not local is."""
    set_switches(monkeypatch, on=True, local=False)
    yield
    oracle_network_settings.cache_clear()


@pytest.fixture
def switched_off(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    set_switches(monkeypatch, on=False)
    yield
    oracle_network_settings.cache_clear()


async def _open(app: FastAPI, key: str, prefix: str | None) -> AsyncIterator[Api]:
    private, public = rsa_pair()
    await store_key(
        app,
        id=key,
        cloud="oracle",
        public_key=public,
        queue_prefix="",
        group_prefix="",
        network_prefix=prefix,
    )
    transport = httpx.ASGITransport(app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as http:
        yield Api(http, private, key)


@pytest.fixture
async def net(oracle_app: FastAPI) -> AsyncIterator[Api]:
    """A key whose network prefix is empty: it may use every name of its tenancy."""
    async for api in _open(oracle_app, KEY, ""):
        yield api


@pytest.fixture
async def narrow(oracle_app: FastAPI) -> AsyncIterator[Api]:
    """The same tenancy, but a key that may use only the names that start with `app-`."""
    async for api in _open(oracle_app, LIMITED, "app-"):
        yield api


@pytest.fixture
async def other_net(oracle_app: FastAPI) -> AsyncIterator[Api]:
    """A key of another tenancy, which may use every name of its own tenancy only."""
    async for api in _open(oracle_app, OTHER_KEY, ""):
        yield api


@pytest.fixture
def ca_secret() -> Iterator[None]:
    """The shared authority needs its secret before it can sign a certificate."""
    authority.use_secret(SECRET)
    yield


def gateway_body(name: str = "gw-1", **extra: object) -> dict[str, object]:
    return {"displayName": name, "compartmentId": COMPARTMENT, "endpointType": "PUBLIC"} | extra


def stock_route(path: str = "/health", status: int = 200, body: str = "ok") -> dict[str, Any]:
    backend = {
        "type": "STOCK_RESPONSE_BACKEND",
        "status": status,
        "body": body,
        "headers": [{"name": "Content-Type", "value": "text/plain"}],
    }
    return {"path": path, "methods": ["GET"], "backend": backend}


def http_route(path: str = "/pets/{id}", url: str = "http://127.0.0.1:9000") -> dict[str, Any]:
    return {"path": path, "methods": ["GET"], "backend": {"type": "HTTP_BACKEND", "url": url}}


def deployment_body(
    gateway_id: str, name: str = "dep-1", prefix: str = "/v1", *routes: dict[str, Any]
) -> dict[str, object]:
    spec = {"routes": list(routes) or [stock_route()]}
    return {
        "displayName": name,
        "compartmentId": COMPARTMENT,
        "gatewayId": gateway_id,
        "pathPrefix": prefix,
        "specification": spec,
    }


def balancer_body(name: str = "lb-1", **extra: object) -> dict[str, object]:
    return {"displayName": name, "compartmentId": COMPARTMENT, "shapeName": "flexible"} | extra


def full_balancer(name: str = "lb-1") -> dict[str, object]:
    """A balancer with one backend set (`web`), one hostname and one listener that uses both."""
    return balancer_body(
        name,
        backendSets={
            "web": {
                "policy": "ROUND_ROBIN",
                "backends": [{"ipAddress": "127.0.0.1", "port": 8080}],
                "healthChecker": {"protocol": "HTTP", "port": 8080, "urlPath": "/"},
            }
        },
        hostnames={"site": {"name": "site", "hostname": "www.example.com"}},
        listeners={
            "http": {
                "name": "http",
                "port": 80,
                "protocol": "HTTP",
                "defaultBackendSetName": "web",
                "hostnameNames": ["site"],
            }
        },
    )


def zone_body(name: str = "example.com", **extra: object) -> dict[str, object]:
    return {"name": name, "compartmentId": COMPARTMENT} | extra


def record(
    domain: str, rtype: str, rdata: str, ttl: int = 300, **extra: object
) -> dict[str, object]:
    return {"domain": domain, "rtype": rtype, "rdata": rdata, "ttl": ttl} | extra


def imported_pair(name: str = "a.example.com") -> tuple[str, str]:
    """A certificate and its unencrypted key, as PEM text, made here for the test."""
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    subject = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, name)])
    now = datetime.now(UTC)
    cert = (
        x509.CertificateBuilder()
        .subject_name(subject)
        .issuer_name(subject)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now)
        .not_valid_after(now + timedelta(days=30))
        .sign(key, hashes.SHA256())
    )
    cert_pem = cert.public_bytes(serialization.Encoding.PEM).decode()
    encoding, form = serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8
    key_pem = key.private_bytes(encoding, form, serialization.NoEncryption()).decode()
    return cert_pem, key_pem


def imported_body(
    name: str = "site", cert: str | None = None, key: str | None = None
) -> dict[str, object]:
    if cert is None or key is None:
        cert, key = imported_pair()
    config = {"configType": "IMPORTED", "certificatePem": cert, "privateKeyPem": key}
    return {"name": name, "compartmentId": COMPARTMENT, "certificateConfig": config}
