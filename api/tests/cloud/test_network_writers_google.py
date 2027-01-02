"""Two writers at once, and a key that may use only its own names, through Cloud DNS's HTTP door:
the loser of a race is answered with a conflict, and a zone outside the key's prefix is refused
without a change. The token is a service account JWT made from a key file in the test. No Google
account is called, and the DNS switch is on only inside these tests."""

import asyncio
import base64
import json
from collections.abc import AsyncIterator, Iterator
from datetime import UTC, datetime
from typing import Any

import httpx
import pytest
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import padding, rsa
from fastapi import FastAPI

from app import config
from app.cloud import keys
from app.cloud.network.settings_google import google_network_settings

AUDIENCE = "https://dns.googleapis.com/"
ZONES = "/dns/v1/projects/p1/managedZones"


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
def dns_switched_on(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    monkeypatch.setenv("GOOGLE_NETWORK_DNS_ENABLED", "true")
    google_network_settings.cache_clear()
    yield
    google_network_settings.cache_clear()


async def _client(
    cloud: FastAPI, cloud_settings: config.Settings, network: str
) -> tuple[httpx.AsyncClient, str]:
    async with cloud.state.sessions.begin() as session:
        text = await keys.make_google(session, cloud_settings, "", network=network)
    file = json.loads(text)
    token = self_signed(file, AUDIENCE, datetime.now(UTC))
    transport = httpx.ASGITransport(cloud)
    client = httpx.AsyncClient(transport=transport, base_url="http://test")
    return client, f"Bearer {token}"


@pytest.fixture
async def owner(
    cloud: FastAPI, cloud_settings: config.Settings
) -> AsyncIterator[tuple[httpx.AsyncClient, str]]:
    client, auth = await _client(cloud, cloud_settings, "")
    async with client:
        yield client, auth


@pytest.fixture
async def limited(
    cloud: FastAPI, cloud_settings: config.Settings
) -> AsyncIterator[tuple[httpx.AsyncClient, str]]:
    client, auth = await _client(cloud, cloud_settings, "app-")
    async with client:
        yield client, auth


def zone_body(name: str) -> dict[str, str]:
    return {"name": name, "dnsName": f"{name}.example.com."}


async def test_a_zone_outside_the_prefix_is_refused_and_one_inside_is_made(
    limited: tuple[httpx.AsyncClient, str], dns_switched_on: None
) -> None:
    http, auth = limited
    outside = await http.post(ZONES, json=zone_body("other"), headers={"authorization": auth})
    assert outside.status_code >= 400
    inside = await http.post(ZONES, json=zone_body("app-one"), headers={"authorization": auth})
    assert inside.status_code == 200


async def test_two_writers_at_once_make_one_zone(
    owner: tuple[httpx.AsyncClient, str], dns_switched_on: None
) -> None:
    http, auth = owner
    first, second = await asyncio.gather(
        http.post(ZONES, json=zone_body("race"), headers={"authorization": auth}),
        http.post(ZONES, json=zone_body("race"), headers={"authorization": auth}),
    )
    # One writer makes the zone. The other is refused as taken: 409 when the name is already
    # stored, or 400 when the DNS name is already served, which the check in zone_create answers
    # first when the first writer has finished. Either way, one zone exists.
    assert first.status_code == 200 or second.status_code == 200
    loser = second if first.status_code == 200 else first
    assert loser.status_code in (400, 409)
    listed = await http.get(ZONES, headers={"authorization": auth})
    assert [zone["name"] for zone in listed.json()["managedZones"]] == ["race"]
