"""Akamai purge checks the common test cannot make: the status, the empty list, and the host."""

from typing import Any

import httpx
import pytest
from pydantic import ValidationError
from samples import Network, assert_nothing_private, load_sample, use_settings

from app.platforms import PlatformError, connect
from app.platforms.cdn import Purger, akamai

URLS = ["https://shop.example.com/a.css", "https://shop.example.com/img/b.png"]
PRIVATE = [*URLS, "test-secret", "test-access", "test-token"]


def _network(response: dict[str, Any], monkeypatch: pytest.MonkeyPatch) -> Network:
    sample = load_sample("cdn", "akamai")
    use_settings(monkeypatch, sample)
    return Network({"response": response}, None, PRIVATE)


async def test_an_empty_list_sends_nothing(monkeypatch: pytest.MonkeyPatch) -> None:
    sample = load_sample("cdn", "akamai")
    network = _network(sample["calls"]["purge"][0]["response"], monkeypatch)
    async with network.client() as http:
        await akamai.connect(http).purge([])
    assert network.requests == []


async def test_a_success_status_other_than_201_is_a_platform_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    network = _network({"status": 200, "body": {"supportId": "x"}}, monkeypatch)
    with pytest.raises(PlatformError) as caught:
        async with network.client() as http:
            await akamai.connect(http).purge(URLS)
    assert (caught.value.code, caught.value.http_status) == ("unexpected_answer", 200)
    assert_nothing_private(caught.value, PRIVATE, "")


async def test_a_201_without_a_support_id_is_a_platform_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    network = _network({"status": 201, "body": {"detail": "Request accepted"}}, monkeypatch)
    with pytest.raises(PlatformError) as caught:
        async with network.client() as http:
            await akamai.connect(http).purge(URLS)
    assert (caught.value.code, caught.value.http_status) == ("unexpected_answer", 201)
    assert_nothing_private(caught.value, PRIVATE, "")


async def test_a_refusal_is_a_platform_error_without_the_urls(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    network = Network({"response": {"status": 403, "body": {"detail": "denied"}}}, None, PRIVATE)
    sample = load_sample("cdn", "akamai")
    use_settings(monkeypatch, sample)
    with pytest.raises(PlatformError) as caught:
        async with network.client() as http:
            await akamai.connect(http).purge(URLS)
    assert caught.value.http_status == 403
    assert_nothing_private(caught.value, PRIVATE, "")


async def test_the_staging_setting_picks_the_staging_network(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    sample = load_sample("cdn", "akamai")
    network = _network(sample["calls"]["purge"][0]["response"], monkeypatch)
    monkeypatch.setenv("AKAMAI_NETWORK", "staging")
    async with network.client() as http:
        await akamai.connect(http).purge(URLS)
    [request] = network.requests
    assert request.url.path == "/ccu/v3/invalidate/url/staging"


async def test_a_host_with_a_scheme_or_path_is_refused_without_showing_it(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    sample = load_sample("cdn", "akamai")
    use_settings(monkeypatch, sample)
    monkeypatch.setenv("AKAMAI_HOST", "https://akab-test.luna.akamaiapis.net/path")
    async with httpx.AsyncClient() as http:
        with pytest.raises(ValueError, match="Set these cdn settings: AKAMAI_HOST") as caught:
            connect("cdn", "akamai", http, Purger)
    assert "akab-test" not in str(caught.value)


def test_an_unknown_network_is_refused(monkeypatch: pytest.MonkeyPatch) -> None:
    sample = load_sample("cdn", "akamai")
    use_settings(monkeypatch, sample)
    monkeypatch.setenv("AKAMAI_NETWORK", "everywhere")
    with pytest.raises(ValidationError):
        akamai.Settings.read()
