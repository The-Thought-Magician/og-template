"""The Amazon network part as a whole: which calls it claims, and what a switched-off service
answers. The services are switched on by a fixture for the other test files; here they are off."""

import json
from collections.abc import AsyncIterator
from urllib.parse import urlencode

import pytest
from fastapi import FastAPI

from app.cloud.network import settings_amazon
from app.cloud.network.amazon import matches
from app.cloud.network.settings_amazon import NetworkSettings

from .conftest import Aws
from .network_support import open_aws

SIGNED = (
    "AWS4-HMAC-SHA256 Credential=key/20270101/us-east-1/{service}/aws4_request, SignedHeaders=host"
)


def _headers(service: str, extra: dict[str, str] | None = None) -> dict[str, str]:
    return {"authorization": SIGNED.format(service=service)} | (extra or {})


@pytest.mark.parametrize(
    ("raw_path", "headers", "claimed"),
    [
        ("/", _headers("elasticloadbalancing"), True),
        ("/", _headers("route53"), True),
        ("/restapis", _headers("apigateway"), True),
        ("/", {"x-amz-target": "CertificateManager.ListCertificates"}, True),
        ("/", _headers("sns"), False),
        ("/", {"x-amz-target": "secretsmanager.GetSecretValue"}, False),
    ],
)
def test_only_the_network_calls_are_claimed(
    raw_path: str, headers: dict[str, str], claimed: bool
) -> None:
    assert matches(raw_path, "", headers) is claimed


@pytest.fixture
async def aws(cloud: FastAPI) -> AsyncIterator[Aws]:
    """This file's client: a key that may use every network name."""
    async for signer in open_aws(cloud):
        yield signer


@pytest.fixture
def all_off(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        settings_amazon,
        "network_settings",
        lambda: NetworkSettings(
            network_gateways_enabled=False,
            network_balancers_enabled=False,
            network_dns_enabled=False,
            network_certificates_enabled=False,
        ),
    )


async def test_a_switched_off_gateway_is_refused_with_a_plain_sentence(
    aws: Aws, all_off: None
) -> None:
    response = await aws.send(
        "POST",
        "/restapis",
        json.dumps({"name": "x"}).encode(),
        {"content-type": "application/json"},
        "apigateway",
    )
    assert response.status_code == 400
    assert response.json()["message"].startswith("API Gateway is off on this server")


async def test_a_switched_off_balancer_is_refused(aws: Aws, all_off: None) -> None:
    body = urlencode({"Action": "CreateLoadBalancer", "Version": "2015-12-01", "Name": "web"})
    response = await aws.send(
        "POST",
        "/",
        body.encode(),
        {"content-type": "application/x-www-form-urlencoded"},
        "elasticloadbalancing",
    )
    assert response.status_code == 400
    assert "Load balancers are off" in response.text


async def test_a_switched_off_certificate_service_is_refused(aws: Aws, all_off: None) -> None:
    response = await aws.send(
        "POST",
        "/",
        b"{}",
        {
            "x-amz-target": "CertificateManager.ListCertificates",
            "content-type": "application/x-amz-json-1.1",
        },
        "acm",
    )
    assert response.status_code == 400
    assert "Certificates are off" in response.json()["message"]
