"""ACM certificates on our authority, every operation over HTTP to the database: request (with its
idempotency token), describe, get, list in pages, options, delete, renew, import, and the tags
under both names, with the refusal of every operation this server does not serve. The authority
is replaced by a fake that returns a certificate made in the test, so no key of the real authority
is used. The service is switched on here; no address is called."""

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

from app.cloud.network import amazon_cert, settings_amazon
from app.cloud.network.settings_amazon import NetworkSettings

from .conftest import Aws
from .network_support import open_aws

ACM = {"content-type": "application/x-amz-json-1.1"}
UNKNOWN = "arn:aws:acm:us-east-1:123456789012:certificate/00000000-0000-0000-0000-000000000000"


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


def key_pem(key: rsa.RSAPrivateKey) -> str:
    return key.private_bytes(
        serialization.Encoding.PEM,
        serialization.PrivateFormat.PKCS8,
        serialization.NoEncryption(),
    ).decode()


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


def error_of(response: httpx.Response) -> str:
    return response.headers.get("x-amzn-errortype", "")


async def request(aws: Aws, name: str, **extra: object) -> str:
    made = await acm(aws, "RequestCertificate", {"DomainName": name, **extra})
    assert made.status_code == 200
    return made.json()["CertificateArn"]


async def test_a_certificate_is_requested_described_and_fetched(aws: Aws, on: None) -> None:
    arn = await request(
        aws,
        "shop.example.test",
        SubjectAlternativeNames=["www.example.test"],
        Tags=[{"Key": "env", "Value": "dev"}],
    )
    described = await acm(aws, "DescribeCertificate", {"CertificateArn": arn})
    assert described.status_code == 200
    cert = described.json()["Certificate"]
    assert cert["DomainName"] == "shop.example.test"
    assert cert["Status"] == "ISSUED"
    assert cert["Type"] == "AMAZON_ISSUED"
    assert sorted(cert["SubjectAlternativeNames"]) == ["shop.example.test", "www.example.test"]
    fetched = await acm(aws, "GetCertificate", {"CertificateArn": arn})
    assert "BEGIN CERTIFICATE" in fetched.json()["Certificate"]
    tags = await acm(aws, "ListTagsForCertificate", {"CertificateArn": arn})
    assert tags.json()["Tags"] == [{"Key": "env", "Value": "dev"}]


async def test_the_same_token_gives_the_same_certificate_or_is_refused(aws: Aws, on: None) -> None:
    first = await request(aws, "a.example.test", IdempotencyToken="tok-1")
    assert await request(aws, "a.example.test", IdempotencyToken="tok-1") == first
    mismatch = await acm(
        aws,
        "RequestCertificate",
        {
            "DomainName": "b.example.test",
            "IdempotencyToken": "tok-1",
        },
    )
    assert mismatch.status_code == 400
    assert error_of(mismatch) == "IdempotentParameterMismatchException"


@pytest.mark.parametrize(
    ("body", "expected"),
    [
        (
            {"DomainName": "a.example.test", "CertificateAuthorityArn": "arn:aws:acm-pca:x"},
            "UnsupportedOperation",
        ),
        ({"DomainName": "a.example.test", "KeyAlgorithm": "EC_prime256v1"}, "UnsupportedOperation"),
        (
            {
                "DomainName": "a.example.test",
                "Options": {"CertificateTransparencyLoggingPreference": "ENABLED"},
            },
            "UnsupportedOperation",
        ),
        ({"DomainName": "a.example.test", "Options": {"Other": "x"}}, "UnsupportedOperation"),
        ({"DomainName": "not a domain"}, "ValidationException"),
        ({"Tags": [{"Key": "a", "Value": "b"}]}, "ValidationError"),
        ({"DomainName": "a.example.test", "Tags": "a"}, "ValidationException"),
        (
            {
                "DomainName": "a.example.test",
                "SubjectAlternativeNames": [f"n{n}.example.test" for n in range(100)],
            },
            "ValidationException",
        ),
    ],
)
async def test_a_request_of_another_kind_is_refused(
    aws: Aws,
    on: None,
    body: dict[str, object],
    expected: str,
) -> None:
    refused = await acm(aws, "RequestCertificate", body)
    assert refused.status_code == 400
    assert error_of(refused) == expected


async def test_certificates_are_listed_in_pages_and_filtered(aws: Aws, on: None) -> None:
    for name in ("a.example.test", "b.example.test", "c.example.test"):
        await request(aws, name)
    first = await acm(aws, "ListCertificates", {"MaxItems": 2})
    assert len(first.json()["CertificateSummaryList"]) == 2
    rest = await acm(
        aws, "ListCertificates", {"MaxItems": 2, "NextToken": first.json()["NextToken"]}
    )
    assert len(rest.json()["CertificateSummaryList"]) == 1
    assert "NextToken" not in rest.json()
    expired = await acm(aws, "ListCertificates", {"CertificateStatuses": ["EXPIRED"]})
    assert expired.json()["CertificateSummaryList"] == []
    other_keys = await acm(aws, "ListCertificates", {"Includes": {"keyTypes": ["EC_prime256v1"]}})
    assert other_keys.json()["CertificateSummaryList"] == []
    rsa_keys = await acm(aws, "ListCertificates", {"Includes": {"keyTypes": ["RSA_2048"]}})
    assert len(rsa_keys.json()["CertificateSummaryList"]) == 3


@pytest.mark.parametrize(
    ("body", "expected"),
    [
        ({"MaxItems": "abc"}, "ValidationException"),
        ({"MaxItems": 0}, "ValidationException"),
        ({"Includes": {"extendedKeyUsage": ["CODE_SIGNING"]}}, "UnsupportedOperation"),
        ({"NextToken": "not-a-token"}, "InvalidNextTokenException"),
    ],
)
async def test_a_bad_list_request_is_refused(
    aws: Aws, on: None, body: dict[str, object], expected: str
) -> None:
    await request(aws, "a.example.test")
    assert error_of(await acm(aws, "ListCertificates", body)) == expected


async def test_certificates_another_key_may_not_use_stay_hidden(
    aws: Aws,
    limited: Aws,
    on: None,
) -> None:
    arn = await request(aws, "hidden.example.test")
    hidden = await acm(limited, "DescribeCertificate", {"CertificateArn": arn})
    assert error_of(hidden) == "ResourceNotFoundException"
    listed = await acm(limited, "ListCertificates", {})
    assert listed.json()["CertificateSummaryList"] == []


async def test_options_are_updated_and_a_certificate_is_deleted(aws: Aws, on: None) -> None:
    arn = await request(aws, "d.example.test")
    updated = await acm(
        aws,
        "UpdateCertificateOptions",
        {
            "CertificateArn": arn,
            "Options": {"CertificateTransparencyLoggingPreference": "DISABLED"},
        },
    )
    assert updated.status_code == 200
    described = await acm(aws, "DescribeCertificate", {"CertificateArn": arn})
    assert described.json()["Certificate"]["Options"] == {
        "CertificateTransparencyLoggingPreference": "DISABLED"
    }
    enabled = await acm(
        aws,
        "UpdateCertificateOptions",
        {
            "CertificateArn": arn,
            "Options": {"CertificateTransparencyLoggingPreference": "ENABLED"},
        },
    )
    assert error_of(enabled) == "UnsupportedOperation"
    assert (await acm(aws, "DeleteCertificate", {"CertificateArn": arn})).status_code == 200
    gone = await acm(aws, "DescribeCertificate", {"CertificateArn": arn})
    assert gone.status_code == 400
    assert error_of(gone) == "ResourceNotFoundException"


async def test_a_certificate_is_renewed_under_the_same_arn(aws: Aws, on: None) -> None:
    arn = await request(aws, "r.example.test")
    before = (await acm(aws, "GetCertificate", {"CertificateArn": arn})).json()["Certificate"]
    assert (await acm(aws, "RenewCertificate", {"CertificateArn": arn})).status_code == 200
    after = (await acm(aws, "GetCertificate", {"CertificateArn": arn})).json()["Certificate"]
    assert after != before
    assert (await acm(aws, "DescribeCertificate", {"CertificateArn": arn})).status_code == 200


async def test_an_imported_certificate_is_imported_and_not_renewed_here(aws: Aws, on: None) -> None:
    key, pem = self_signed(["imp.example.test"])
    made = await acm(aws, "ImportCertificate", {"Certificate": pem, "PrivateKey": key_pem(key)})
    assert made.status_code == 200
    arn = made.json()["CertificateArn"]
    described = await acm(aws, "DescribeCertificate", {"CertificateArn": arn})
    assert described.json()["Certificate"]["Type"] == "IMPORTED"
    assert (
        error_of(await acm(aws, "RenewCertificate", {"CertificateArn": arn}))
        == "UnsupportedOperation"
    )
    again = await acm(
        aws,
        "ImportCertificate",
        {"Certificate": pem, "PrivateKey": key_pem(key), "CertificateArn": arn},
    )
    assert error_of(again) == "UnsupportedOperation"


@pytest.mark.parametrize("case", ["other-key", "not-a-certificate", "not-a-key"])
async def test_an_import_with_a_bad_pair_is_refused(aws: Aws, on: None, case: str) -> None:
    key, pem = self_signed(["bad.example.test"])
    other, _ = self_signed(["other.example.test"])
    body: dict[str, object] = {"Certificate": pem, "PrivateKey": key_pem(key)}
    if case == "other-key":
        body["PrivateKey"] = key_pem(other)
    elif case == "not-a-certificate":
        body["Certificate"] = "not a pem certificate"
    else:
        body["PrivateKey"] = "not a pem key"
    assert error_of(await acm(aws, "ImportCertificate", body)) == "ValidationException"


async def test_tags_are_added_listed_and_removed_under_both_names(aws: Aws, on: None) -> None:
    arn = await request(aws, "t.example.test")
    added = await acm(
        aws,
        "AddTagsToCertificate",
        {
            "CertificateArn": arn,
            "Tags": [{"Key": "a", "Value": "1"}, {"Key": "b", "Value": "2"}],
        },
    )
    assert added.status_code == 200
    listed = await acm(aws, "ListTagsForCertificate", {"CertificateArn": arn})
    assert {tag["Key"]: tag["Value"] for tag in listed.json()["Tags"]} == {"a": "1", "b": "2"}
    assert (
        await acm(
            aws,
            "RemoveTagsFromCertificate",
            {
                "CertificateArn": arn,
                "Tags": [{"Key": "a"}],
            },
        )
    ).status_code == 200
    assert (
        await acm(
            aws,
            "TagResource",
            {
                "ResourceArn": arn,
                "Tags": [{"Key": "c", "Value": "3"}],
            },
        )
    ).status_code == 200
    assert (
        await acm(aws, "UntagResource", {"ResourceArn": arn, "TagKeys": ["b"]})
    ).status_code == 200
    final = await acm(aws, "ListTagsForResource", {"ResourceArn": arn})
    assert [tag["Key"] for tag in final.json()["Tags"]] == ["c"]


async def test_a_tag_on_another_kind_or_a_missing_certificate_is_refused(
    aws: Aws, on: None
) -> None:
    other = "arn:aws:acm:us-east-1:123456789012:other/x"
    assert (
        error_of(await acm(aws, "ListTagsForResource", {"ResourceArn": other}))
        == "UnsupportedOperation"
    )
    assert (
        error_of(await acm(aws, "ListTagsForResource", {"ResourceArn": UNKNOWN}))
        == "ResourceNotFoundException"
    )
    assert (
        error_of(
            await acm(
                aws,
                "AddTagsToCertificate",
                {
                    "CertificateArn": UNKNOWN,
                    "Tags": [{"Key": "a", "Value": "1"}],
                },
            )
        )
        == "ResourceNotFoundException"
    )


async def test_a_missing_certificate_is_not_found(aws: Aws, on: None) -> None:
    for operation in (
        "DescribeCertificate",
        "GetCertificate",
        "DeleteCertificate",
        "RenewCertificate",
    ):
        assert (
            error_of(await acm(aws, operation, {"CertificateArn": UNKNOWN}))
            == "ResourceNotFoundException"
        )


@pytest.mark.parametrize("operation", sorted(amazon_cert.REFUSED))
async def test_every_refused_operation_says_why(aws: Aws, on: None, operation: str) -> None:
    refused = await acm(aws, operation, {})
    assert refused.status_code == 400
    assert error_of(refused) == "UnsupportedOperation"


async def test_an_unknown_operation_is_refused(aws: Aws, on: None) -> None:
    assert error_of(await acm(aws, "NoSuchOperation", {})) == "UnknownOperationException"
