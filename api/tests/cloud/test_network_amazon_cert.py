"""ACM certificates on our authority: request, describe, get, list, import, renew, tags and the
refusals. The authority is replaced by a fake that returns a certificate made in the test, so no
key of the real authority is used. The services are switched on here."""

import json
from collections.abc import AsyncIterator, Iterator
from datetime import UTC, datetime, timedelta

import httpx
import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.x509.oid import NameOID
from fastapi import FastAPI

from app.cloud.call import Refused
from app.cloud.network import amazon_cert, settings_amazon
from app.cloud.network.settings_amazon import NetworkSettings

from .conftest import Aws
from .network_support import open_aws

ACM = {"content-type": "application/x-amz-json-1.1"}


def self_signed(names: list[str]) -> tuple[rsa.RSAPrivateKey, str]:
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    subject = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, names[0])])
    now = datetime.now(UTC)
    cert = (
        x509.CertificateBuilder()
        .subject_name(subject)
        .issuer_name(subject)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - timedelta(minutes=5))
        .not_valid_after(now + timedelta(days=30))
        .add_extension(x509.SubjectAlternativeName([x509.DNSName(n) for n in names]), False)
        .sign(key, hashes.SHA256())
    )
    return key, cert.public_bytes(serialization.Encoding.PEM).decode()


@pytest.fixture
def on(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    monkeypatch.setattr(
        settings_amazon,
        "network_settings",
        lambda: NetworkSettings(
            network_gateways_enabled=False,
            network_balancers_enabled=False,
            network_dns_enabled=False,
            network_certificates_enabled=True,
        ),
    )

    async def fake_issue(session: object, names: list[str], days: int) -> tuple[str, str]:
        _, pem = self_signed(names)
        return pem, ""

    monkeypatch.setattr(amazon_cert.authority, "issue", fake_issue)
    yield


@pytest.fixture
async def aws(cloud: FastAPI) -> AsyncIterator[Aws]:
    """This file's client: a key that may use every network name."""
    async for signer in open_aws(cloud):
        yield signer


async def acm(aws: Aws, operation: str, body: dict[str, object]) -> httpx.Response:
    headers = ACM | {"x-amz-target": f"CertificateManager.{operation}"}
    return await aws.send("POST", "/", json.dumps(body).encode(), headers, "acm")


async def request(aws: Aws, name: str = "example.test", **extra: object) -> str:
    made = await acm(aws, "RequestCertificate", {"DomainName": name, **extra})
    assert made.status_code == 200
    return made.json()["CertificateArn"]


async def test_a_certificate_is_requested_described_and_listed(aws: Aws, on: None) -> None:
    arn = await request(aws, "www.example.test", SubjectAlternativeNames=["example.test"])
    assert arn.startswith("arn:aws:acm:us-east-1:")
    described = (await acm(aws, "DescribeCertificate", {"CertificateArn": arn})).json()
    assert described["Certificate"]["Status"] == "ISSUED"
    assert described["Certificate"]["SubjectAlternativeNames"] == [
        "www.example.test",
        "example.test",
    ]
    got = (await acm(aws, "GetCertificate", {"CertificateArn": arn})).json()
    assert got["Certificate"].startswith("-----BEGIN CERTIFICATE-----")
    listed = (await acm(aws, "ListCertificates", {})).json()
    assert [item["CertificateArn"] for item in listed["CertificateSummaryList"]] == [arn]


async def test_the_same_token_gives_the_same_certificate(aws: Aws, on: None) -> None:
    first = await request(aws, "idem.test", IdempotencyToken="tok-1")
    second = await request(aws, "idem.test", IdempotencyToken="tok-1")
    assert first == second
    other = await acm(
        aws, "RequestCertificate", {"DomainName": "other.test", "IdempotencyToken": "tok-1"}
    )
    assert other.headers["x-amzn-errortype"] == "IdempotentParameterMismatchException"


async def test_a_transparency_log_is_refused_and_a_private_key_is_not_exported(
    aws: Aws, on: None
) -> None:
    logged = await acm(
        aws,
        "RequestCertificate",
        {
            "DomainName": "log.test",
            "Options": {"CertificateTransparencyLoggingPreference": "ENABLED"},
        },
    )
    assert logged.status_code == 400
    arn = await request(aws, "export.test")
    exported = await acm(aws, "ExportCertificate", {"CertificateArn": arn, "Passphrase": "x"})
    assert exported.status_code == 400
    assert "private key" in exported.json()["message"]


async def test_an_import_with_a_key_that_does_not_match_is_refused(aws: Aws, on: None) -> None:
    _, pem = self_signed(["imp.test"])
    other_key, _ = self_signed(["other.test"])  # the key of another certificate
    key_pem = other_key.private_bytes(
        serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()
    ).decode()
    refused = await acm(aws, "ImportCertificate", {"Certificate": pem, "PrivateKey": key_pem})
    assert refused.status_code == 400
    assert "does not match" in refused.json()["message"]


async def test_tags_and_delete_round_trip(aws: Aws, on: None) -> None:
    arn = await request(aws, "tags.test")
    await acm(
        aws,
        "AddTagsToCertificate",
        {"CertificateArn": arn, "Tags": [{"Key": "team", "Value": "web"}]},
    )
    tags = (await acm(aws, "ListTagsForCertificate", {"CertificateArn": arn})).json()
    assert tags["Tags"] == [{"Key": "team", "Value": "web"}]
    assert (await acm(aws, "DeleteCertificate", {"CertificateArn": arn})).status_code == 200
    gone = await acm(aws, "DescribeCertificate", {"CertificateArn": arn})
    assert gone.headers["x-amzn-errortype"] == "ResourceNotFoundException"


async def test_renewal_keeps_the_arn(aws: Aws, on: None) -> None:
    arn = await request(aws, "renew.test")
    renewed = await acm(aws, "RenewCertificate", {"CertificateArn": arn})
    assert renewed.status_code == 200
    assert (await acm(aws, "DescribeCertificate", {"CertificateArn": arn})).status_code == 200


def cert_of(common: str | None, sans: list[str] | None) -> x509.Certificate:
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    subject = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, common)] if common else [])
    now = datetime.now(UTC)
    builder = (
        x509.CertificateBuilder()
        .subject_name(subject)
        .issuer_name(subject)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - timedelta(minutes=5))
        .not_valid_after(now + timedelta(days=30))
    )
    if sans is not None:
        alternative = x509.SubjectAlternativeName([x509.DNSName(name) for name in sans])
        builder = builder.add_extension(alternative, False)
    return builder.sign(key, hashes.SHA256())


def test_names_come_from_the_common_name_and_the_alternative_names() -> None:
    assert amazon_cert._names_of(cert_of("only.test", None)) == ["only.test"]
    assert amazon_cert._names_of(cert_of("top.test", ["a.test"])) == ["top.test", "a.test"]
    assert amazon_cert._names_of(cert_of("a.test", ["a.test", "b.test"])) == ["a.test", "b.test"]


def test_a_certificate_that_names_no_domain_is_refused() -> None:
    with pytest.raises(Refused) as refused:
        amazon_cert._names_of(cert_of(None, None))
    assert refused.value.message == "The certificate names no domain."


async def test_names_are_capped_and_repeated_once(aws: Aws, on: None) -> None:
    too_many = [f"n{index}.test" for index in range(100)]
    refused = await acm(
        aws, "RequestCertificate", {"DomainName": "cap.test", "SubjectAlternativeNames": too_many}
    )
    assert refused.status_code == 400
    assert "at most 100 names" in refused.json()["message"]
    arn = await request(aws, "dup.test", SubjectAlternativeNames=["dup.test", "dup.test"])
    described = (await acm(aws, "DescribeCertificate", {"CertificateArn": arn})).json()
    assert described["Certificate"]["SubjectAlternativeNames"] == ["dup.test"]


async def test_a_tag_that_is_not_a_key_and_value_is_refused(aws: Aws, on: None) -> None:
    refused = await acm(aws, "RequestCertificate", {"DomainName": "tag.test", "Tags": ["team"]})
    assert refused.status_code == 400
    assert "A tag is a Key and a Value." in refused.json()["message"]


async def test_the_certificate_limit_refuses_a_request_and_an_import(
    aws: Aws, on: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(amazon_cert, "MAX_CERTIFICATES", 1)
    await request(aws, "first.test")
    refused = await acm(aws, "RequestCertificate", {"DomainName": "second.test"})
    assert refused.headers["x-amzn-errortype"] == "LimitExceededException"
    key, pem = self_signed(["imp.test"])
    key_pem = key.private_bytes(
        serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()
    ).decode()
    refused = await acm(aws, "ImportCertificate", {"Certificate": pem, "PrivateKey": key_pem})
    assert refused.headers["x-amzn-errortype"] == "LimitExceededException"


async def test_a_call_signed_with_another_secret_is_refused(aws: Aws, on: None) -> None:
    wrong = Aws(aws.http, "test-key", "not-the-secret")
    refused = await acm(wrong, "ListCertificates", {})
    assert refused.status_code >= 400
    assert refused.headers["x-amzn-errortype"] == "SignatureDoesNotMatch"


def test_a_serial_number_is_written_in_pairs_of_digits() -> None:
    assert amazon_cert._serial(0xABC) == "0a:bc"
    assert amazon_cert._serial(0xAB) == "ab"
    assert amazon_cert._serial(5) == "05"
