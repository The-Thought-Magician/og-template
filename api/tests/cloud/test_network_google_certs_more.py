"""Certificate Manager's DNS authorizations, certificate issuance configs and trust configs, through
the HTTP door to the database: every operation of the three collections, and every refusal. A
managed certificate is issued only when its DNS authorization's CNAME is in a zone this machine
answers from, so the zone is made through Cloud DNS's own door in the test. No Google account is
called; the switches are on only inside these tests, and the CA is our own authority."""

import base64
import json
import ssl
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
from app.cloud.network import acme, authority, google_certs_dns, google_certs_trust
from app.cloud.network.settings_acme import AcmeSettings
from app.cloud.network.settings_google import google_network_settings

from .network_google_support import leaf_pair

AUDIENCE = "https://certificatemanager.googleapis.com/"
DNS_AUDIENCE = "https://dns.googleapis.com/"
BASE = "/v1/projects/p1/locations/global"
DNS = "/dns/v1/projects/p1/managedZones"
APP = "app.example.test"
ZONE_NAME = "example-zone"
AUTH = "projects/p1/locations/global/dnsAuthorizations/auth-a"
ISSUER = "projects/p1/locations/global/certificateIssuanceConfigs/rsa-90"
TRUST = "projects/p1/locations/global/trustConfigs/acme-trust"
DAY_90 = "7776000s"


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


@pytest.fixture
def switched_on(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    monkeypatch.setenv("GOOGLE_NETWORK_CERTIFICATES_ENABLED", "true")
    monkeypatch.setenv("GOOGLE_NETWORK_DNS_ENABLED", "true")
    google_network_settings.cache_clear()
    yield
    google_network_settings.cache_clear()


@pytest.fixture
async def owner(
    cloud: FastAPI, cloud_settings: config.Settings
) -> AsyncIterator[tuple[httpx.AsyncClient, dict[str, Any]]]:
    async with cloud.state.sessions.begin() as session:
        text = await keys.make_google(session, cloud_settings, "", network="")
    client = httpx.AsyncClient(transport=httpx.ASGITransport(cloud), base_url="http://test")
    async with client:
        yield client, json.loads(text)


async def call(
    owner_: tuple[httpx.AsyncClient, dict[str, Any]],
    method: str,
    path: str,
    body: Any = None,
    audience: str = AUDIENCE,
) -> httpx.Response:
    client, file = owner_
    token = self_signed(file, audience, datetime.now(UTC))
    return await client.request(
        method, path, json=body, headers={"Authorization": f"Bearer {token}"}
    )


def ca_pem(common: str, *, ca: bool = True) -> str:
    key = ec.generate_private_key(ec.SECP256R1())
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, common)])
    now = datetime.now(UTC)
    cert = (
        x509.CertificateBuilder()
        .subject_name(name)
        .issuer_name(name)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - timedelta(days=1))
        .not_valid_after(now + timedelta(days=30))
        .add_extension(x509.BasicConstraints(ca=ca, path_length=None), critical=True)
        .sign(key, hashes.SHA256())
    )
    return cert.public_bytes(serialization.Encoding.PEM).decode("ascii")


async def _zone_and_record(owner_: tuple[httpx.AsyncClient, dict[str, Any]], target: str) -> None:
    made = await call(
        owner_, "POST", DNS, {"name": ZONE_NAME, "dnsName": "example.test."}, DNS_AUDIENCE
    )
    assert made.status_code == 200, made.text
    change = await call(
        owner_,
        "POST",
        f"{DNS}/{ZONE_NAME}/changes",
        {
            "additions": [
                {
                    "name": f"_acme-challenge.{APP}.",
                    "type": "CNAME",
                    "ttl": 300,
                    "rrdatas": [target],
                }
            ]
        },
        DNS_AUDIENCE,
    )
    assert change.status_code == 200, change.text


# --- DNS authorizations ---------------------------------------------------------------------


async def test_a_dns_authorization_is_made_read_listed_and_patched(
    owner: Any, switched_on: None
) -> None:
    made = await call(
        owner,
        "POST",
        f"{BASE}/dnsAuthorizations?dnsAuthorizationId=auth-a",
        {"domain": APP, "description": "first"},
    )  # noqa: E501
    assert made.status_code == 200, made.text
    doc = made.json()
    assert doc["done"] is True
    record = doc["response"]["dnsResourceRecord"]
    assert record["name"] == f"_acme-challenge.{APP}."
    assert record["type"] == "CNAME"
    assert record["data"].endswith(".local.")
    got = await call(owner, "GET", f"{BASE}/dnsAuthorizations/auth-a")
    assert got.json()["domain"] == APP
    listed = await call(owner, "GET", f"{BASE}/dnsAuthorizations")
    assert [item["name"] for item in listed.json()["dnsAuthorizations"]] == [AUTH]
    patched = await call(
        owner,
        "PATCH",
        f"{BASE}/dnsAuthorizations/auth-a",
        {"description": "second", "labels": {"k": "v"}},
    )  # noqa: E501
    assert patched.status_code == 200
    assert (await call(owner, "GET", f"{BASE}/dnsAuthorizations/auth-a")).json()["labels"] == {
        "k": "v"
    }
    gone = await call(owner, "DELETE", f"{BASE}/dnsAuthorizations/auth-a")
    assert gone.status_code == 200
    assert (await call(owner, "GET", f"{BASE}/dnsAuthorizations/auth-a")).status_code == 404


async def test_dns_authorization_refusals(owner: Any, switched_on: None) -> None:
    url = f"{BASE}/dnsAuthorizations"
    assert (
        await call(owner, "POST", f"{url}?dnsAuthorizationId=w", {"domain": "*.example.test"})
    ).status_code == 400
    assert (
        await call(
            owner,
            "POST",
            f"{url}?dnsAuthorizationId=p",
            {"domain": APP, "type": "PER_PROJECT_RECORD"},
        )
    ).status_code == 501  # noqa: E501
    assert (
        await call(
            owner, "POST", f"{url}?dnsAuthorizationId=t", {"domain": APP, "type": "SOMETHING"}
        )
    ).status_code == 400  # noqa: E501
    assert (
        await call(owner, "POST", f"{url}?dnsAuthorizationId=Bad_Name", {"domain": APP})
    ).status_code == 400
    assert (await call(owner, "POST", url, {"domain": APP})).status_code == 400
    assert (
        await call(owner, "POST", f"{url}?dnsAuthorizationId=auth-a", {"domain": APP})
    ).status_code == 200
    assert (
        await call(owner, "POST", f"{url}?dnsAuthorizationId=auth-a", {"domain": APP})
    ).status_code == 409
    moved = await call(owner, "PATCH", f"{url}/auth-a", {"domain": "other.example.test"})
    assert moved.status_code == 400
    assert moved.json()["error"]["status"] == "FAILED_PRECONDITION"
    assert (await call(owner, "GET", f"{url}/missing")).status_code == 404
    assert (await call(owner, "PATCH", f"{url}/missing", {})).status_code == 404
    assert (await call(owner, "DELETE", f"{url}/missing")).status_code == 404


async def test_a_certificate_needs_its_cname_in_a_zone_we_answer_from(
    owner: Any, switched_on: None
) -> None:
    made = await call(
        owner, "POST", f"{BASE}/dnsAuthorizations?dnsAuthorizationId=auth-a", {"domain": APP}
    )
    target = made.json()["response"]["dnsResourceRecord"]["data"]
    body = {"managed": {"domains": [APP], "dnsAuthorizations": [AUTH]}}
    refused = await call(owner, "POST", f"{BASE}/certificates?certificateId=cert-a", body)
    assert refused.status_code == 400
    assert refused.json()["error"]["status"] == "FAILED_PRECONDITION"
    await _zone_and_record(owner, target)
    made_cert = await call(owner, "POST", f"{BASE}/certificates?certificateId=cert-a", body)
    assert made_cert.status_code == 200, made_cert.text
    managed = (await call(owner, "GET", f"{BASE}/certificates/cert-a")).json()["managed"]
    assert managed["dnsAuthorizations"] == [AUTH]
    assert managed["domains"] == [APP]
    in_use = await call(owner, "DELETE", f"{BASE}/dnsAuthorizations/auth-a")
    assert in_use.status_code == 400
    assert in_use.json()["error"]["status"] == "FAILED_PRECONDITION"


async def test_a_domain_with_no_authorization_is_refused(owner: Any, switched_on: None) -> None:
    made = await call(
        owner, "POST", f"{BASE}/dnsAuthorizations?dnsAuthorizationId=auth-a", {"domain": APP}
    )
    await _zone_and_record(owner, made.json()["response"]["dnsResourceRecord"]["data"])
    other = {"managed": {"domains": ["other.example.test"], "dnsAuthorizations": [AUTH]}}
    refused = await call(owner, "POST", f"{BASE}/certificates?certificateId=cert-b", other)
    assert refused.status_code == 400
    wrong_place = {
        "managed": {
            "domains": [APP],
            "dnsAuthorizations": ["projects/p2/locations/global/dnsAuthorizations/auth-a"],
        }
    }  # noqa: E501
    assert (
        await call(owner, "POST", f"{BASE}/certificates?certificateId=cert-c", wrong_place)
    ).status_code == 400


# --- Issuance configs -----------------------------------------------------------------------


async def test_an_issuance_config_is_made_read_listed_and_patched(
    owner: Any, switched_on: None
) -> None:
    url = f"{BASE}/certificateIssuanceConfigs"
    body = {
        "keyAlgorithm": "RSA_2048",
        "lifetime": DAY_90,
        "rotationWindowPercentage": 66,
        "description": "a",
    }
    made = await call(owner, "POST", f"{url}?certificateIssuanceConfigId=rsa-90", body)
    assert made.status_code == 200, made.text
    assert made.json()["response"]["lifetime"] == DAY_90
    assert (await call(owner, "GET", f"{url}/rsa-90")).json()["keyAlgorithm"] == "RSA_2048"
    listed = await call(owner, "GET", url)
    assert [item["name"] for item in listed.json()["certificateIssuanceConfigs"]] == [ISSUER]
    patched = await call(
        owner, "PATCH", f"{url}/rsa-90", {"rotationWindowPercentage": 50, "labels": {"a": "b"}}
    )
    assert patched.status_code == 200
    assert (await call(owner, "GET", f"{url}/rsa-90")).json()["rotationWindowPercentage"] == 50
    assert (await call(owner, "DELETE", f"{url}/rsa-90")).status_code == 200
    assert (await call(owner, "GET", f"{url}/rsa-90")).status_code == 404


async def test_issuance_config_refusals(owner: Any, switched_on: None) -> None:
    url = f"{BASE}/certificateIssuanceConfigs"
    good = {"keyAlgorithm": "RSA_2048", "lifetime": DAY_90, "rotationWindowPercentage": 66}
    for bad_lifetime in ("100s", "7777000s", "0s", "31536000000s", "ninety days"):
        assert (
            await call(
                owner,
                "POST",
                f"{url}?certificateIssuanceConfigId=x",
                {**good, "lifetime": bad_lifetime},
            )
        ).status_code == 400  # noqa: E501
    assert (
        await call(
            owner,
            "POST",
            f"{url}?certificateIssuanceConfigId=x",
            {**good, "keyAlgorithm": "KEY_ALGORITHM_UNSPECIFIED"},
        )
    ).status_code == 400  # noqa: E501
    assert (
        await call(
            owner,
            "POST",
            f"{url}?certificateIssuanceConfigId=x",
            {**good, "rotationWindowPercentage": 0},
        )
    ).status_code == 400  # noqa: E501
    assert (
        await call(
            owner,
            "POST",
            f"{url}?certificateIssuanceConfigId=x",
            {**good, "rotationWindowPercentage": True},
        )
    ).status_code == 400  # noqa: E501
    ca_service = {
        **good,
        "certificateAuthorityConfig": {"certificateAuthorityServiceConfig": {"caPool": "p"}},
    }
    assert (
        await call(owner, "POST", f"{url}?certificateIssuanceConfigId=x", ca_service)
    ).status_code == 501
    assert (
        await call(owner, "POST", f"{url}?certificateIssuanceConfigId=rsa-90", good)
    ).status_code == 200
    assert (
        await call(owner, "POST", f"{url}?certificateIssuanceConfigId=rsa-90", good)
    ).status_code == 409
    changed_key = await call(owner, "PATCH", f"{url}/rsa-90", {"keyAlgorithm": "ECDSA_P256"})
    assert changed_key.status_code == 400
    changed_life = await call(owner, "PATCH", f"{url}/rsa-90", {"lifetime": "31536000s"})
    assert changed_life.status_code == 400
    assert (await call(owner, "PATCH", f"{url}/missing", {})).status_code == 404
    assert (await call(owner, "DELETE", f"{url}/missing")).status_code == 404


async def test_a_managed_certificate_takes_its_lifetime_from_the_config(
    owner: Any, switched_on: None
) -> None:
    await call(
        owner,
        "POST",
        f"{BASE}/certificateIssuanceConfigs?certificateIssuanceConfigId=rsa-90",
        {
            "keyAlgorithm": "RSA_2048",
            "lifetime": DAY_90,
            "rotationWindowPercentage": 66,
        },
    )  # noqa: E501
    body = {"managed": {"domains": ["lived.example.test"], "issuanceConfig": ISSUER}}
    made = await call(owner, "POST", f"{BASE}/certificates?certificateId=cert-life", body)
    assert made.status_code == 200, made.text
    expire = datetime.fromisoformat(made.json()["response"]["expireTime"].replace("Z", "+00:00"))
    remaining = expire - datetime.now(UTC)
    assert timedelta(days=89) < remaining <= timedelta(days=90, minutes=1)
    assert (await call(owner, "GET", f"{BASE}/certificates/cert-life")).json()["managed"][
        "issuanceConfig"
    ] == ISSUER
    in_use = await call(owner, "DELETE", f"{BASE}/certificateIssuanceConfigs/rsa-90")
    assert in_use.status_code == 400
    assert in_use.json()["error"]["status"] == "FAILED_PRECONDITION"


async def test_a_key_the_issuer_does_not_make_is_refused(
    owner: Any, switched_on: None, monkeypatch: pytest.MonkeyPatch
) -> None:  # noqa: E501
    await call(
        owner,
        "POST",
        f"{BASE}/certificateIssuanceConfigs?certificateIssuanceConfigId=rsa-90",
        {
            "keyAlgorithm": "RSA_2048",
            "lifetime": DAY_90,
            "rotationWindowPercentage": 66,
        },
    )  # noqa: E501
    monkeypatch.setattr(
        google_certs_dns,
        "acme_settings",
        lambda: AcmeSettings(network_acme_directory="https://ca.example.test/dir"),
    )  # noqa: E501
    body = {"managed": {"domains": ["acme.example.test"], "issuanceConfig": ISSUER}}
    refused = await call(owner, "POST", f"{BASE}/certificates?certificateId=cert-acme", body)
    assert refused.status_code == 501
    assert "ECDSA_P256" in refused.json()["error"]["message"]


# --- Trust configs --------------------------------------------------------------------------


def _trust_body(common: str = "Test CA") -> dict[str, Any]:
    return {
        "trustStores": [
            {"trustAnchors": [{"pemCertificate": ca_pem(common)}], "intermediateCas": []}
        ]
    }


async def test_a_trust_config_is_made_read_listed_patched_and_deleted(
    owner: Any, switched_on: None
) -> None:
    url = f"{BASE}/trustConfigs"
    made = await call(owner, "POST", f"{url}?trustConfigId=acme-trust", _trust_body())
    assert made.status_code == 200, made.text
    stored = made.json()["response"]["trustStores"][0]["trustAnchors"][0]["pemCertificate"]
    assert stored.startswith("-----BEGIN CERTIFICATE-----")
    assert (await call(owner, "GET", f"{url}/acme-trust")).json()["name"] == TRUST
    listed = await call(owner, "GET", url)
    assert [item["name"] for item in listed.json()["trustConfigs"]] == [TRUST]
    patched = await call(
        owner,
        "PATCH",
        f"{url}/acme-trust",
        {"description": "kept", "trustStores": _trust_body("Other CA")["trustStores"]},
    )  # noqa: E501
    assert patched.status_code == 200
    assert (await call(owner, "DELETE", f"{url}/acme-trust")).status_code == 200
    assert (await call(owner, "GET", f"{url}/acme-trust")).status_code == 404


async def test_trust_config_refusals(owner: Any, switched_on: None) -> None:
    url = f"{BASE}/trustConfigs"
    leaf = {
        "trustStores": [
            {"trustAnchors": [{"pemCertificate": ca_pem("Leaf", ca=False)}], "intermediateCas": []}
        ]
    }
    assert (await call(owner, "POST", f"{url}?trustConfigId=t1", leaf)).status_code == 400
    not_pem = {
        "trustStores": [
            {"trustAnchors": [{"pemCertificate": "not a certificate"}], "intermediateCas": []}
        ]
    }
    assert (await call(owner, "POST", f"{url}?trustConfigId=t2", not_pem)).status_code == 400
    no_anchor = {
        "trustStores": [{"trustAnchors": [], "intermediateCas": [{"pemCertificate": ca_pem("I")}]}]
    }
    assert (await call(owner, "POST", f"{url}?trustConfigId=t3", no_anchor)).status_code == 400
    assert (
        await call(owner, "POST", f"{url}?trustConfigId=t4", {"trustStores": []})
    ).status_code == 400
    allow = {**_trust_body(), "allowlistedCertificates": [{"pemCertificate": ca_pem("Allow")}]}
    assert (await call(owner, "POST", f"{url}?trustConfigId=t5", allow)).status_code == 501
    spiffe = {**_trust_body(), "spiffeTrustStores": {"td": {"trustAnchors": []}}}
    assert (await call(owner, "POST", f"{url}?trustConfigId=t6", spiffe)).status_code == 501
    assert (await call(owner, "PATCH", f"{url}/missing", {})).status_code == 404
    assert (await call(owner, "DELETE", f"{url}/missing")).status_code == 404


async def test_the_acme_setting_names_a_trust_config_that_cannot_be_deleted(
    owner: Any, switched_on: None, monkeypatch: pytest.MonkeyPatch
) -> None:  # noqa: E501
    await call(owner, "POST", f"{BASE}/trustConfigs?trustConfigId=acme-trust", _trust_body())
    monkeypatch.setattr(
        google_certs_trust, "acme_settings", lambda: AcmeSettings(network_acme_trust_config=TRUST)
    )
    refused = await call(owner, "DELETE", f"{BASE}/trustConfigs/acme-trust")
    assert refused.status_code == 400
    assert refused.json()["error"]["status"] == "FAILED_PRECONDITION"


async def test_the_acme_client_trusts_only_the_named_config(
    cloud: FastAPI, owner: Any, switched_on: None
) -> None:  # noqa: E501
    await call(owner, "POST", f"{BASE}/trustConfigs?trustConfigId=acme-trust", _trust_body())
    async with cloud.state.sessions.begin() as session:
        pems = await google_certs_trust.anchors_pem(session, TRUST)
        context = await google_certs_trust.trust_context(session, TRUST)
        default = await google_certs_trust.trust_context(session, None)
    assert len(pems) == 1
    assert isinstance(context, ssl.SSLContext)
    assert context.verify_mode == ssl.CERT_REQUIRED
    assert len(context.get_ca_certs()) == 1
    assert default is True
    async with cloud.state.sessions.begin() as session:
        with pytest.raises(acme.AcmeError):
            await google_certs_trust.anchors_pem(session, f"{BASE}/trustConfigs/none")
        with pytest.raises(acme.AcmeError):
            await google_certs_trust.anchors_pem(
                session, "projects/p1/locations/global/certificates/x"
            )
        with pytest.raises(acme.AcmeError):
            await google_certs_trust.anchors_pem(
                session, TRUST.replace("trustConfigs/acme-trust", "trustConfigs/missing")
            )


def test_the_acme_settings_have_no_trust_config_by_default() -> None:
    assert AcmeSettings().network_acme_trust_config is None
    assert authority.LEAF_MAX_DAYS == google_certs_dns.MAX_DAYS


def _plain_root() -> str:
    """A self-signed certificate with no constraints: a trust config does not take it as a root."""
    key = ec.generate_private_key(ec.SECP256R1())
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "Plain root")])
    now = datetime.now(UTC)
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
    return cert.public_bytes(serialization.Encoding.PEM).decode()


async def test_certificates_refuse_a_scope_two_kinds_or_no_key_and_take_labels(
    owner: Any, switched_on: None
) -> None:
    cert, key = leaf_pair(APP)
    url = f"{BASE}/certificates?certificateId="
    self_managed = {"pemCertificate": cert, "pemPrivateKey": key}
    cases: list[tuple[dict[str, Any], int]] = [
        ({"scope": "EDGE_CACHE", "selfManaged": self_managed}, 501),
        ({"selfManaged": self_managed, "managed": {"domains": [APP]}}, 400),
        ({"selfManaged": {"pemCertificate": cert}}, 400),
        ({"labels": {str(i): "v" for i in range(65)}, "selfManaged": self_managed}, 400),
    ]
    for number, (body, status) in enumerate(cases):
        made = await call(owner, "POST", f"{url}cert-x{number}", body)
        assert made.status_code == status, f"{body.keys()}: {made.status_code} {made.text}"
    labelled = await call(
        owner, "POST", f"{url}cert-l", {"labels": {"env": "t"}, "selfManaged": self_managed}
    )
    assert labelled.status_code == 200, labelled.text
    patched = await call(owner, "PATCH", f"{BASE}/certificates/cert-l", {"labels": {"env": "prod"}})
    assert patched.status_code == 200, patched.text
    read = await call(owner, "GET", f"{BASE}/certificates/cert-l")
    assert read.json()["labels"] == {"env": "prod"}
    second = await call(owner, "POST", f"{url}cert-m", {"selfManaged": self_managed})
    assert second.status_code == 200, second.text
    page = await call(owner, "GET", f"{BASE}/certificates?pageSize=1")
    assert page.json()["nextPageToken"], "the certificates are paged"


async def test_certificate_map_entries_check_their_certificate_and_matcher(
    owner: Any, switched_on: None
) -> None:
    cert, key = leaf_pair(APP)
    made = await call(
        owner,
        "POST",
        f"{BASE}/certificates?certificateId=cert-e",
        {"selfManaged": {"pemCertificate": cert, "pemPrivateKey": key}},
    )
    assert made.status_code == 200, made.text
    assert (
        await call(owner, "POST", f"{BASE}/certificateMaps?certificateMapId=map-e", {})
    ).status_code == 200
    entries = f"{BASE}/certificateMaps/map-e/certificateMapEntries"
    mine = "projects/p1/locations/global/certificates/cert-e"
    cases: list[tuple[dict[str, Any], int]] = [
        ({"hostname": APP, "certificates": []}, 400),
        (
            {"hostname": APP, "certificates": ["projects/other/locations/global/certificates/x"]},
            400,
        ),
        (
            {"hostname": APP, "certificates": ["projects/p1/locations/global/certificates/absent"]},
            404,
        ),
        ({"matcher": "OTHER", "certificates": [mine]}, 501),
    ]
    for number, (body, status) in enumerate(cases):
        made_entry = await call(owner, "POST", f"{entries}?certificateMapEntryId=e{number}", body)
        assert made_entry.status_code == status, (
            f"{body}: {made_entry.status_code} {made_entry.text}"
        )
    primary = await call(
        owner,
        "POST",
        f"{entries}?certificateMapEntryId=primary",
        {"matcher": "PRIMARY", "certificates": [mine]},
    )
    assert primary.status_code == 200, primary.text
    patched = await call(owner, "PATCH", f"{entries}/primary", {"description": "main"})
    assert patched.status_code == 200, patched.text
    spare = await call(
        owner,
        "POST",
        f"{BASE}/certificates?certificateId=cert-n",
        {"selfManaged": {"pemCertificate": cert, "pemPrivateKey": key}},
    )
    assert spare.status_code == 200, spare.text
    assert (await call(owner, "DELETE", f"{BASE}/certificates/cert-n")).status_code == 200
    blocked = await call(owner, "DELETE", f"{BASE}/certificates/cert-e")
    assert blocked.status_code == 400, "a certificate an entry uses is kept"


async def test_a_trust_config_refuses_a_root_with_no_constraints_and_takes_labels(
    owner: Any, switched_on: None
) -> None:
    url = f"{BASE}/trustConfigs"
    plain = {
        "trustStores": [
            {"trustAnchors": [{"pemCertificate": _plain_root()}], "intermediateCas": []}
        ]
    }
    assert (await call(owner, "POST", f"{url}?trustConfigId=plain", plain)).status_code == 400
    listed = {"trustStores": [{"trustAnchors": "x", "intermediateCas": []}]}
    assert (await call(owner, "POST", f"{url}?trustConfigId=listed", listed)).status_code == 400
    body = {**_trust_body(), "labels": {"env": "t"}}
    made = await call(owner, "POST", f"{url}?trustConfigId=labelled", body)
    assert made.status_code == 200, made.text
    patched = await call(owner, "PATCH", f"{url}/labelled", {"labels": {"env": "prod"}})
    assert patched.status_code == 200, patched.text
    assert (await call(owner, "GET", f"{url}/labelled")).json()["labels"] == {"env": "prod"}


async def test_a_dns_authorization_and_an_issuance_config_change_only_the_fields_sent(
    owner: Any, switched_on: None
) -> None:
    auth_url = f"{BASE}/dnsAuthorizations"
    made = await call(owner, "POST", f"{auth_url}?dnsAuthorizationId=auth-p", {"domain": APP})
    assert made.status_code == 200, made.text
    labels = await call(owner, "PATCH", f"{auth_url}/auth-p", {"labels": {"env": "t"}})
    assert labels.status_code == 200, labels.text
    described = await call(owner, "PATCH", f"{auth_url}/auth-p", {"description": "d"})
    assert described.status_code == 200, described.text
    other = await call(owner, "PATCH", f"{auth_url}/auth-p", {"domain": "other.example.test"})
    assert other.status_code == 400, "the domain of an authorization cannot change"
    issuer_url = f"{BASE}/certificateIssuanceConfigs"
    body = {"keyAlgorithm": "RSA_2048", "lifetime": DAY_90, "rotationWindowPercentage": 66}
    made_config = await call(owner, "POST", f"{issuer_url}?certificateIssuanceConfigId=rsa-p", body)
    assert made_config.status_code == 200, made_config.text
    bare = await call(owner, "PATCH", f"{issuer_url}/rsa-p", {"description": "d"})
    assert bare.status_code == 200, bare.text
    keyed = await call(owner, "PATCH", f"{issuer_url}/rsa-p", {"keyAlgorithm": "RSA_2048"})
    assert keyed.status_code == 200, keyed.text
    changed = await call(owner, "PATCH", f"{issuer_url}/rsa-p", {"keyAlgorithm": "ECDSA_P256"})
    assert changed.status_code == 400, "the key algorithm of a config cannot change"


async def test_a_map_takes_labels_and_refuses_a_field_it_does_not_run(
    owner: Any, switched_on: None
) -> None:
    url = f"{BASE}/certificateMaps"
    refused = await call(owner, "POST", f"{url}?certificateMapId=map-r", {"gclbTargets": [{}]})
    assert refused.status_code == 501, refused.text
    made = await call(
        owner, "POST", f"{url}?certificateMapId=map-l", {"description": "m", "labels": {"env": "t"}}
    )
    assert made.status_code == 200, made.text
    patched = await call(owner, "PATCH", f"{url}/map-l", {"labels": {"env": "prod"}})
    assert patched.status_code == 200, patched.text
    assert (await call(owner, "GET", f"{url}/map-l")).json()["labels"] == {"env": "prod"}


async def test_a_cname_is_looked_for_in_every_zone_and_an_unused_authorization_goes(
    owner: Any, switched_on: None
) -> None:
    made = await call(
        owner, "POST", f"{BASE}/dnsAuthorizations?dnsAuthorizationId=auth-a", {"domain": APP}
    )
    target = made.json()["response"]["dnsResourceRecord"]["data"]
    blank = await call(
        owner, "POST", DNS, {"name": "aaa-blank", "dnsName": "blank.test."}, DNS_AUDIENCE
    )
    assert blank.status_code == 200, blank.text
    await _zone_and_record(owner, target)
    body = {"managed": {"domains": [APP], "dnsAuthorizations": [AUTH]}}
    made_cert = await call(owner, "POST", f"{BASE}/certificates?certificateId=cert-a", body)
    assert made_cert.status_code == 200, made_cert.text
    spare = await call(
        owner,
        "POST",
        f"{BASE}/dnsAuthorizations?dnsAuthorizationId=auth-b",
        {"domain": "b.example.test"},
    )
    assert spare.status_code == 200, spare.text
    gone = await call(owner, "DELETE", f"{BASE}/dnsAuthorizations/auth-b")
    assert gone.status_code == 200, "an authorization no certificate uses can be deleted"
