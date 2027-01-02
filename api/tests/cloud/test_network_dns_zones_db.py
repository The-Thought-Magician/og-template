"""The zones the DNS server serves, read from the Google tables: a zone needs a name that ends in a
dot, its records go to the zone they name, and a record of a type we do not answer is left out.
The Google source is switched on here, as it is off by default."""

from collections.abc import AsyncIterator

import pytest
from fastapi import FastAPI

from app.cloud.network import dns_server
from app.cloud.network.settings_google import google_network_settings
from app.cloud.network.tables_google import NetworkGoogleRecord, NetworkGoogleResource


@pytest.fixture
async def dns_on(monkeypatch: pytest.MonkeyPatch) -> AsyncIterator[None]:
    monkeypatch.setenv("GOOGLE_NETWORK_DNS_ENABLED", "true")
    google_network_settings.cache_clear()
    yield
    google_network_settings.cache_clear()


def _zone(name: str, body: dict[str, object], version: int = 1) -> NetworkGoogleResource:
    return NetworkGoogleResource(
        service="dns",
        project="p1",
        location="global",
        collection="managedZones",
        name=name,
        body=body,
        version=version,
    )


async def test_the_zones_come_from_the_google_tables(cloud: FastAPI, dns_on: None) -> None:
    async with cloud.state.sessions.begin() as session:
        session.add_all(
            [
                _zone("zone-a", {"dnsName": "example.test.", "nameServers": ["ns1.local."]}, 3),
                _zone("zone-b", {"dnsName": "no-dot", "nameServers": ["ns1.local."]}),
                _zone("zone-c", {"dnsName": "empty.test.", "nameServers": []}),
                NetworkGoogleRecord(
                    project="p1",
                    zone="zone-a",
                    name="www.example.test.",
                    type="A",
                    ttl=60,
                    rrdatas=["192.0.2.1"],
                ),
                NetworkGoogleRecord(
                    project="p1",
                    zone="zone-a",
                    name="odd.example.test.",
                    type="NOPE",
                    ttl=60,
                    rrdatas=["1"],
                ),
                NetworkGoogleRecord(
                    project="p1",
                    zone="gone",
                    name="y.",
                    type="A",
                    ttl=60,
                    rrdatas=["192.0.2.2"],
                ),
            ]
        )
    async with cloud.state.sessions.begin() as session:
        found = {zone.name: zone for zone in await dns_server.zones(session)}
    assert set(found) == {"example.test.", "empty.test."}
    example = found["example.test."]
    assert example.serial == 3
    assert example.rrsets[("www.example.test.", 1)] == (60, ["192.0.2.1"])
    assert not any(name.startswith(("odd.", "y.")) for name, _ in example.rrsets)
    assert found["empty.test."].rrsets == {}
