"""Compute SSL certificates through the HTTP door: a self-managed certificate is checked and kept,
with or without alternative names; a managed one is issued by our own authority for its domains;
and a key that does not fit the certificate, or is not a kind of key the machine runs, is refused.
A key whose network names are limited to one prefix is refused a name outside it."""

import json
from datetime import UTC, datetime, timedelta

import httpx
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec, x25519
from cryptography.x509.oid import NameOID
from fastapi import FastAPI

from app import config
from app.cloud import keys

from .network_google_support import (
    COMPUTE,
    COMPUTE_AUD,
    DNS,
    DNS_AUD,
    Google,
    google,  # noqa: F401 (the fixtures are used by name)
    leaf_pair,
    switches,  # noqa: F401 (the fixtures are used by name)
)

SSLS = f"{COMPUTE}/p1/global/sslCertificates"


def _no_san_pair() -> tuple[str, str]:
    """A self-signed certificate with no alternative names, and its key."""
    key = ec.generate_private_key(ec.SECP256R1())
    now = datetime.now(UTC)
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "no-san.test")])
    cert = (
        x509.CertificateBuilder()
        .subject_name(name)
        .issuer_name(name)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - timedelta(minutes=5))
        .not_valid_after(now + timedelta(days=30))
        .sign(key, hashes.SHA256())
    )
    key_pem = key.private_bytes(
        serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()
    )
    return cert.public_bytes(serialization.Encoding.PEM).decode(), key_pem.decode()


async def test_a_self_managed_certificate_is_kept_with_or_without_alternative_names(
    google: Google,
) -> None:
    cert, key = leaf_pair("app.example.test")
    made = await google.send(
        COMPUTE_AUD, "POST", SSLS, {"name": "ssl-a", "certificate": cert, "privateKey": key}
    )
    assert made.status_code == 200, made.text
    read = await google.send(COMPUTE_AUD, "GET", f"{SSLS}/ssl-a")
    assert read.json()["type"] == "SELF_MANAGED"
    assert "app.example.test" in read.json()["subjectAlternativeNames"]
    bare_cert, bare_key = _no_san_pair()
    bare = await google.send(
        COMPUTE_AUD,
        "POST",
        SSLS,
        {"name": "ssl-b", "certificate": bare_cert, "privateKey": bare_key},
    )
    assert bare.status_code == 200, bare.text
    read_bare = await google.send(COMPUTE_AUD, "GET", f"{SSLS}/ssl-b")
    assert read_bare.json()["subjectAlternativeNames"] == []


async def test_a_self_managed_certificate_is_refused_when_its_parts_do_not_fit(
    google: Google,
) -> None:
    cert, _ = leaf_pair("app.example.test")
    _, other_key = leaf_pair("other.example.test")
    unsupported_key = x25519.X25519PrivateKey.generate().private_bytes(
        serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()
    )
    cases: list[tuple[dict[str, object], int]] = [
        ({"name": "ssl-k1", "certificate": cert}, 400),
        ({"name": "ssl-k2", "certificate": cert, "privateKey": other_key}, 400),
        ({"name": "ssl-k3", "certificate": cert, "privateKey": unsupported_key.decode()}, 400),
        ({"name": "ssl-k4", "type": "OTHER"}, 501),
    ]
    for body, status in cases:
        made = await google.send(COMPUTE_AUD, "POST", SSLS, body)
        assert made.status_code == status, f"{body['name']}: {made.status_code} {made.text}"


async def test_a_managed_certificate_is_issued_for_its_domains(google: Google) -> None:
    made = await google.send(
        COMPUTE_AUD,
        "POST",
        SSLS,
        {"name": "ssl-m", "managed": {"domains": ["App.Example.test", "*.example.test"]}},
    )
    assert made.status_code == 200, made.text
    read = await google.send(COMPUTE_AUD, "GET", f"{SSLS}/ssl-m")
    assert read.json()["type"] == "MANAGED"
    assert read.json()["managed"]["domains"] == ["app.example.test", "*.example.test"]
    for domains in ([], ["bad_domain"], ["a.test"] * 101, "a.test"):
        refused = await google.send(
            COMPUTE_AUD, "POST", SSLS, {"name": "ssl-n", "managed": {"domains": domains}}
        )
        assert refused.status_code == 400, f"{domains}: {refused.text}"


async def test_a_key_limited_to_a_prefix_is_refused_a_name_outside_it(
    cloud: FastAPI, cloud_settings: config.Settings, switches: None
) -> None:
    async with cloud.state.sessions.begin() as session:
        text = await keys.make_google(session, cloud_settings, "", network="app-")
    client = httpx.AsyncClient(transport=httpx.ASGITransport(cloud), base_url="http://test")
    limited = Google(client, json.loads(text))
    async with client:
        refused = await limited.send(DNS_AUD, "POST", DNS, {"name": "other", "dnsName": "o.test."})
        assert refused.status_code == 403
        made = await limited.send(DNS_AUD, "POST", DNS, {"name": "app-zone", "dnsName": "z.test."})
        assert made.status_code == 200, made.text
