"""Which addresses the Google network part claims, and how its door answers the ones it does not
run, the ones it does not know, the ones sent with a token for another service, and the ones of a
service that is switched off. The claims are checked without a database; the answers go through
the HTTP door."""

import json
from pathlib import Path

import httpx
import pytest
from fastapi import FastAPI

from app import config
from app.cloud import keys
from app.cloud.network import google as network_google
from app.cloud.network.settings_google import google_network_settings

from .network_google_support import (
    CERT_AUD,
    DNS_AUD,
    GATEWAY,
    GATEWAY_AUD,
    Google,
    google,  # noqa: F401 (the fixtures are used by name)
    switches,  # noqa: F401 (the fixtures are used by name)
)


def test_the_network_part_claims_only_its_own_addresses() -> None:
    claimed = [
        "/compute/v1/projects/p1/global/urlMaps",
        "/dns/v1/projects/p1/managedZones",
        "/v1/projects/p1/locations/global/apis",
    ]
    for path in claimed:
        assert network_google.matches(path, "", {}) is True, path
    unclaimed = [
        "/compute/v1/projects/p1/zones/us-central1-a/operations/operation-vm-1",
        "/compute/v1/projects/p1/global/urlMaps/x/bogus",
        "/compute/v1/projects//global/urlMaps",
        "/other/v1/projects/p1",
    ]
    for path in unclaimed:
        assert network_google.matches(path, "", {}) is False, path


async def test_an_address_this_part_does_not_know_is_answered_not_found(google: Google) -> None:
    answer = await google.send(GATEWAY_AUD, "GET", f"{GATEWAY}/apis/api-a/unknownthing")
    assert answer.status_code == 404, answer.text
    empty = await google.send(DNS_AUD, "GET", "/dns/v1/projects//managedZones")
    assert empty.status_code == 404, empty.text


async def test_a_call_in_another_location_is_not_found_here(google: Google) -> None:
    answer = await google.send(GATEWAY_AUD, "GET", "/v1/projects/p1/locations/europe-west1/apis")
    assert answer.status_code == 404


async def test_a_token_for_another_service_is_refused(google: Google) -> None:
    answer = await google.send(CERT_AUD, "GET", f"{GATEWAY}/apis")
    assert answer.status_code in (401, 403), answer.text


async def test_a_switched_off_service_is_refused_with_the_setting_to_turn_it_on(
    cloud: FastAPI,
    cloud_settings: config.Settings,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    monkeypatch.chdir(tmp_path)
    google_network_settings.cache_clear()
    async with cloud.state.sessions.begin() as session:
        text = await keys.make_google(session, cloud_settings, "", network="")
    client = httpx.AsyncClient(transport=httpx.ASGITransport(cloud), base_url="http://test")
    off = Google(client, json.loads(text))
    async with client:
        answer = await off.send(GATEWAY_AUD, "POST", f"{GATEWAY}/apis?apiId=api-x", {})
    assert answer.status_code == 501
    assert "GOOGLE_NETWORK_GATEWAYS_ENABLED=true" in answer.text
    google_network_settings.cache_clear()


def test_an_address_with_an_empty_segment_or_an_unknown_collection_names_no_service() -> None:
    assert network_google._service("/dns/v1/projects//managedZones") is None
    assert network_google._service("/v1/projects/p1/locations/global/bogus") is None
    assert network_google._service("/v1/projects//locations/global/apis") is None
