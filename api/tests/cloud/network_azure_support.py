"""Helpers for the Azure network tests: the switches turned on by environment, a key and a bearer
token for the resource manager, and the calls of each part. No Azure account is called; every key
is made in the test."""

import json
from collections.abc import AsyncIterator, Iterator
from typing import Any

import httpx
import pytest
from fastapi import FastAPI

from app.cloud.keys import make_azure
from app.cloud.network import settings_amazon, settings_azure
from app.config import Settings

ARM_SCOPE = "https://management.azure.com/.default"
SUB = "11111111-2222-3333-4444-555555555555"
GROUP = "rg-test"
BASE = f"/subscriptions/{SUB}/resourceGroups/{GROUP}/providers"
DNS = "2018-05-01"
NETWORK = "2026-07-01"
APIM = "2024-05-01"
CERT = "2024-11-01"
SWITCHES = (
    "NETWORK_GATEWAYS_ENABLED",
    "NETWORK_BALANCERS_ENABLED",
    "NETWORK_DNS_ENABLED",
    "NETWORK_CERTIFICATES_ENABLED",
)


def _clear() -> None:
    settings_amazon.network_settings.cache_clear()
    settings_azure.azure_network_settings.cache_clear()


@pytest.fixture(autouse=True)
def reset_settings() -> Iterator[None]:
    """Clears the settings caches after each test, so the next one reads its own environment."""
    yield
    _clear()


@pytest.fixture
async def http(cloud: FastAPI) -> AsyncIterator[httpx.AsyncClient]:
    """A client that calls the app in memory, as the other cloud tests do."""
    transport = httpx.ASGITransport(cloud)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        yield client


@pytest.fixture
async def creds(cloud: FastAPI, cloud_settings: Settings) -> dict[str, str]:
    """An Azure key with an empty network prefix, so it may use every name."""
    return await make_key(cloud, cloud_settings, "")


@pytest.fixture
async def headers(http: httpx.AsyncClient, creds: dict[str, str]) -> dict[str, str]:
    return await bearer(http, creds)


def switch(monkeypatch: pytest.MonkeyPatch, *on: str, **values: str) -> None:
    """Turns the named switches on and the others off, and sets the given values, then clears the
    caches so the settings are read again."""
    for name in SWITCHES:
        monkeypatch.setenv(name, "true" if name in on else "false")
    for name, value in values.items():
        monkeypatch.setenv(name, value)
    _clear()


async def make_key(cloud: FastAPI, settings: Settings, network: str | None) -> dict[str, str]:
    """A new Azure key whose network prefix is `network`, as the owner's key would be."""
    async with cloud.state.sessions.begin() as session:
        text = await make_azure(session, settings, None, network=network)
    return dict(line.split("=", 1) for line in text.splitlines())


async def bearer(http: httpx.AsyncClient, creds: dict[str, str]) -> dict[str, str]:
    """A token for the resource manager, from our own token address."""
    response = await http.post(
        f"/{creds['AZURE_TENANT_ID']}/oauth2/v2.0/token",
        data={
            "grant_type": "client_credentials",
            "client_id": creds["AZURE_CLIENT_ID"],
            "client_secret": creds["AZURE_CLIENT_SECRET"],
            "scope": ARM_SCOPE,
        },
    )
    assert response.status_code == 200, response.text
    return {"authorization": f"Bearer {response.json()['access_token']}"}


async def call(
    http: httpx.AsyncClient,
    method: str,
    path: str,
    headers: dict[str, str],
    api: str,
    body: Any = None,
    extra: dict[str, str] | None = None,
) -> httpx.Response:
    """One ARM call with its api-version. A body is sent as JSON."""
    params = {"api-version": api} | (extra or {})
    content = None if body is None else json.dumps(body)
    return await http.request(method, path, params=params, headers=headers, content=content)


def zone_path(name: str, *parts: str) -> str:
    return "/".join([f"{BASE}/Microsoft.Network/dnsZones/{name}", *parts])


def error_code(response: httpx.Response) -> str:
    return response.json()["error"]["code"]
