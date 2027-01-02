"""Two writers at once, and a key that may use only its own names, through the HTTP doors of three
clouds (Amazon Route 53, Oracle DNS and gateways, Azure API Management). The loser of a race is
told to try again with the cloud's conflict, and a name outside the key's prefix is refused without
a change. Google's door needs its own key helper and is not covered here. No cloud is called."""

import asyncio
from collections.abc import AsyncIterator, Iterator

import httpx
import pytest
from fastapi import FastAPI

from app import config
from app.cloud.auth import add_key
from app.cloud.network import settings_amazon
from app.cloud.network.settings_amazon import NetworkSettings

from .conftest import SECRET, Aws
from .network_azure_support import APIM, BASE, bearer, call, make_key, switch
from .network_support import open_aws
from .secrets_support import rsa_pair, store_key
from .topics_oracle_support import COMPARTMENT, Api, oracle_app  # noqa: F401 (the fixture is used by name)

XML = {"content-type": "text/xml"}
NS = 'xmlns="https://route53.amazonaws.com/doc/2013-04-01/"'
ZONE_PATH = "/2013-04-01/hostedzone"
GATEWAYS = "/20190501/gateways"
ZONES = "/20180115/zones"
ORACLE_FLAGS = ("ORACLE_NETWORK_GATEWAYS_ENABLED", "ORACLE_NETWORK_DNS_ENABLED")
APIS = f"{BASE}/Microsoft.ApiManagement/service"


def zone_xml(name: str, reference: str) -> bytes:
    return (
        f"<CreateHostedZoneRequest {NS}><Name>{name}</Name>"
        f"<CallerReference>{reference}</CallerReference></CreateHostedZoneRequest>"
    ).encode()


@pytest.fixture
def dns_on(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    monkeypatch.setattr(
        settings_amazon,
        "network_settings",
        lambda: NetworkSettings(
            network_gateways_enabled=False,
            network_balancers_enabled=False,
            network_dns_enabled=True,
            network_certificates_enabled=False,
        ),
    )
    yield


@pytest.fixture
async def aws(cloud: FastAPI) -> AsyncIterator[Aws]:
    async for signer in open_aws(cloud):
        yield signer


@pytest.fixture
async def limited_aws(cloud: FastAPI) -> AsyncIterator[Aws]:
    """A key whose network prefix is `app-`: it may use only the names that start with it."""
    async with cloud.state.sessions.begin() as session:
        await add_key(session, SECRET, None, None, "lim-key", "lim-secret", network_prefix="app-")
    transport = httpx.ASGITransport(cloud)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as http:
        yield Aws(http, "lim-key", "lim-secret")


async def test_a_zone_outside_the_prefix_is_refused_and_one_inside_is_made(
    limited_aws: Aws, dns_on: None
) -> None:
    outside = await limited_aws.send(
        "POST", ZONE_PATH, zone_xml("other.example.com", "ref-out"), XML, "route53"
    )
    assert outside.status_code >= 400
    inside = await limited_aws.send(
        "POST", ZONE_PATH, zone_xml("app-one.example.com", "ref-in"), XML, "route53"
    )
    assert inside.status_code == 201


async def test_two_writers_at_once_make_one_zone(aws: Aws, dns_on: None) -> None:
    first, second = await asyncio.gather(
        aws.send("POST", ZONE_PATH, zone_xml("race.example.com", "same-ref"), XML, "route53"),
        aws.send("POST", ZONE_PATH, zone_xml("race.example.com", "same-ref"), XML, "route53"),
    )
    assert sorted([first.status_code, second.status_code]) == [201, 409]


@pytest.fixture
async def oracle_api(oracle_app: FastAPI) -> AsyncIterator[Api]:
    """An Oracle key that may use every network name."""
    private, public = rsa_pair()
    await store_key(
        oracle_app,
        id="race-key",
        cloud="oracle",
        public_key=public,
        queue_prefix="",
        group_prefix="",
        network_prefix="",
    )
    transport = httpx.ASGITransport(oracle_app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as http:
        yield Api(http, private, "race-key")


@pytest.fixture
async def oracle_limited(oracle_app: FastAPI) -> AsyncIterator[Api]:
    """An Oracle key that may use only the names that start with `app-`."""
    private, public = rsa_pair()
    await store_key(
        oracle_app,
        id="lim-oracle",
        cloud="oracle",
        public_key=public,
        queue_prefix="app-",
        group_prefix="app-",
        network_prefix="app-",
    )
    transport = httpx.ASGITransport(oracle_app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as http:
        yield Api(http, private, "lim-oracle")


@pytest.fixture
def oracle_switched(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    from app.cloud.network.settings_oracle import oracle_network_settings

    for name in ORACLE_FLAGS:
        monkeypatch.setenv(name, "true")
    oracle_network_settings.cache_clear()
    yield
    oracle_network_settings.cache_clear()


def gateway_body(name: str) -> dict[str, object]:
    return {"displayName": name, "compartmentId": COMPARTMENT, "endpointType": "PUBLIC"}


async def test_an_oracle_gateway_outside_the_prefix_is_hidden_and_refused(
    oracle_api: Api, oracle_limited: Api, oracle_switched: None
) -> None:
    assert (await oracle_api.send("POST", GATEWAYS, gateway_body("other-gw"))).status_code in (
        200,
        201,
        202,
    )
    refused = await oracle_limited.send("POST", GATEWAYS, gateway_body("other-two"))
    assert refused.status_code == 404
    assert (await oracle_limited.send("POST", GATEWAYS, gateway_body("app-gw"))).status_code in (
        200,
        201,
        202,
    )
    listed = await oracle_limited.send("GET", GATEWAYS)
    assert [item["displayName"] for item in listed.json()["items"]] == ["app-gw"]


async def test_two_oracle_writers_at_once_make_one_zone(
    oracle_api: Api, oracle_switched: None
) -> None:
    body = {"name": "race.example.com", "compartmentId": COMPARTMENT}
    first, second = await asyncio.gather(
        oracle_api.send("POST", ZONES, body),
        oracle_api.send("POST", ZONES, body),
    )
    assert sorted([first.status_code, second.status_code]) == [201, 409]


@pytest.fixture
def apim_on(monkeypatch: pytest.MonkeyPatch) -> None:
    switch(monkeypatch, "NETWORK_GATEWAYS_ENABLED")


SERVICE = {
    "location": "local",
    "sku": {"name": "Developer", "capacity": 1},
    "properties": {"publisherEmail": "owner@example.com", "publisherName": "Owner"},
}


async def test_azure_apis_of_a_service_outside_the_prefix_are_refused(
    cloud: FastAPI, cloud_settings: config.Settings, apim_on: None
) -> None:
    owner = await make_key(cloud, cloud_settings, "")
    limited = await make_key(cloud, cloud_settings, "app-")
    transport = httpx.ASGITransport(cloud)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as http:
        owner_headers = await bearer(http, owner)
        limited_headers = await bearer(http, limited)
        made = await call(http, "PUT", f"{APIS}/other", owner_headers, APIM, body=SERVICE)
        assert made.status_code == 201, made.text
        listed = await call(http, "GET", f"{APIS}/other/apis", limited_headers, APIM)
        assert listed.status_code == 403
        assert listed.json()["error"]["code"] == "AuthorizationFailed"


async def test_two_azure_writers_at_once_make_one_service(
    cloud: FastAPI, cloud_settings: config.Settings, apim_on: None
) -> None:
    owner = await make_key(cloud, cloud_settings, "")
    transport = httpx.ASGITransport(cloud)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as http:
        headers = await bearer(http, owner)
        first, second = await asyncio.gather(
            call(http, "PUT", f"{APIS}/race", headers, APIM, body=SERVICE),
            call(http, "PUT", f"{APIS}/race", headers, APIM, body=SERVICE),
        )
    codes = {first.status_code, second.status_code}
    assert 201 in codes, "one writer makes the service"
    assert 500 not in codes, "the other is answered, never failed"
    assert codes <= {200, 201, 409}
