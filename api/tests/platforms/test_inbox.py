"""The common test every inbox platform passes. Each one has a sample in samples/inbox/."""

import importlib
import json
from types import ModuleType
from typing import Any

import httpx
import pytest
from samples import (
    FAULTS,
    Network,
    assert_nothing_private,
    load_sample,
    platform_names,
    private_settings,
    sample_names,
    use_settings,
)

from app.platforms import PlatformError
from app.platforms.inbox import Received, Unfetchable, resend

FEATURE = "inbox"
NAMES = platform_names(FEATURE)
RAW = b"From: sender@example.com\r\nSubject: Test subject\r\n\r\nTest body\r\n"
MESSAGE_ID = "4ef9a417-02e9-4d39-ad75-9611e0fcc33c"
API = "https://api.resend.com/emails/receiving"


def platform(name: str) -> ModuleType:
    return importlib.import_module(f"app.platforms.{FEATURE}.{name}")


def test_every_platform_has_a_sample_and_every_sample_a_platform() -> None:
    assert sample_names(FEATURE) == NAMES


class Server:
    """Answers each request with the next response, and keeps the requests."""

    def __init__(self, *responses: httpx.Response | Exception) -> None:
        self.responses = list(responses)
        self.requests: list[httpx.Request] = []

    def client(self) -> httpx.AsyncClient:
        return httpx.AsyncClient(transport=httpx.MockTransport(self._answer))

    def _answer(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        response = self.responses.pop(0)
        if isinstance(response, Exception):
            raise response
        return response


def answer(sample: dict[str, Any], **changes: object) -> httpx.Response:
    return httpx.Response(sample["response"]["status"], json=sample["response"]["body"] | changes)


def assert_documented(request: httpx.Request, documented: dict[str, Any]) -> None:
    assert request.method == documented["method"]
    assert str(request.url) == documented["url"]
    for name, expected in documented["headers"].items():
        assert request.headers.get(name) == expected, name


@pytest.mark.parametrize("name", NAMES)
async def test_lists_and_fetches_with_the_documented_requests(
    name: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    sample = load_sample(FEATURE, name)
    use_settings(monkeypatch, sample)
    server = Server(
        answer(sample["list"]), answer(sample["retrieve"]), httpx.Response(200, content=RAW)
    )
    async with server.client() as http:
        source = platform(name).connect(http)
        pages = [page async for page in source.pages()]
        received = await source.fetch(MESSAGE_ID)
    assert pages == [["a39999a6-88e3-48b1-888b-beaabcde1b33"]]
    assert received == Received(MESSAGE_ID, ["delivered@resend.dev", "forwarded@example.com"], RAW)
    listed, retrieved, downloaded = server.requests
    assert_documented(listed, sample["list"]["request"])
    assert_documented(retrieved, sample["retrieve"]["request"])
    assert downloaded.method == "GET"
    body = sample["retrieve"]["response"]["body"]
    assert str(downloaded.url) == body["raw"]["download_url"]
    assert "authorization" not in downloaded.headers
    assert "test-key" not in json.dumps(dict(downloaded.headers))


@pytest.mark.parametrize("fault", FAULTS)
@pytest.mark.parametrize("name", NAMES)
async def test_failure_is_a_platform_error_with_nothing_private(
    name: str, fault: str, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    sample = load_sample(FEATURE, name)
    use_settings(monkeypatch, sample)
    private = private_settings(sample)
    network = Network(sample["list"], fault, private)
    async with network.client() as http:
        source = platform(name).connect(http)
        for attempt in (anext(source.pages()), source.fetch(MESSAGE_ID)):
            with pytest.raises(PlatformError) as caught:
                await attempt
            assert caught.value.platform == platform(name).PLATFORM.name
            assert not isinstance(caught.value, Unfetchable)
            assert_nothing_private(caught.value, private, caplog.text)


@pytest.fixture
def key(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("RESEND_API_KEY", "test-key")
    monkeypatch.setattr(resend, "PAUSE", 0)


def page(*ids: str, has_more: bool) -> httpx.Response:
    return httpx.Response(200, json={"has_more": has_more, "data": [{"id": i} for i in ids]})


def email(url: str = "https://files.example.com/raw?Signature=test-signature") -> httpx.Response:
    return httpx.Response(200, json={"to": ["a@example.com"], "raw": {"download_url": url}})


async def test_follows_every_page(key: None) -> None:
    server = Server(page("c", "b", has_more=True), page("a", has_more=False))
    async with server.client() as http:
        assert [p async for p in resend.connect(http).pages()] == [["c", "b"], ["a"]]
    assert [str(r.url) for r in server.requests] == [f"{API}?limit=100", f"{API}?limit=100&after=b"]


async def test_an_empty_page_ends_the_list_even_if_more_is_claimed(key: None) -> None:
    server = Server(page(has_more=True))
    async with server.client() as http:
        assert [p async for p in resend.connect(http).pages()] == [[]]


async def test_waits_and_asks_again_after_429(key: None) -> None:
    server = Server(httpx.Response(429), page("a", has_more=False))
    async with server.client() as http:
        assert [p async for p in resend.connect(http).pages()] == [["a"]]
    assert len(server.requests) == 2


async def test_gives_up_after_repeated_429(key: None) -> None:
    server = Server(*[httpx.Response(429) for _ in range(resend.TRIES)])
    async with server.client() as http:
        with pytest.raises(PlatformError) as caught:
            await anext(resend.connect(http).pages())
    assert caught.value.http_status == 429
    assert server.responses == []


@pytest.mark.parametrize(
    ("responses", "code"),
    [
        ([httpx.Response(404, json={"name": "not_found"})], None),
        ([httpx.Response(403, json={"name": "email_above_quota"})], "email_above_quota"),
        ([httpx.Response(200, json={"raw": None})], "NoRawMessage"),
        ([email("http://files.example.com/raw")], "NotHttps"),
    ],
)
async def test_a_message_that_can_never_be_fetched(
    responses: list[httpx.Response], code: str | None, key: None
) -> None:
    server = Server(*responses)
    async with server.client() as http:
        with pytest.raises(Unfetchable) as caught:
            await resend.connect(http).fetch("x")
    assert caught.value.code == code
    assert len(server.requests) == 1


async def test_stops_reading_a_raw_message_over_the_limit(
    key: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(resend, "MAX_RAW", 3)
    server = Server(email(), httpx.Response(200, content=b"four"))
    async with server.client() as http:
        with pytest.raises(Unfetchable) as caught:
            await resend.connect(http).fetch("x")
    assert caught.value.code == "TooLarge"


@pytest.mark.parametrize(
    "download",
    [
        httpx.Response(302, headers={"Location": "http://elsewhere.example.com"}),
        httpx.Response(403),
        httpx.ReadTimeout("test-signature"),
    ],
)
async def test_a_failed_download_can_be_tried_again_and_hides_the_address(
    download: httpx.Response | Exception, key: None, caplog: pytest.LogCaptureFixture
) -> None:
    server = Server(email(), download)
    async with server.client() as http:
        with pytest.raises(PlatformError) as caught:
            await resend.connect(http).fetch("x")
    assert not isinstance(caught.value, Unfetchable)
    assert len(server.requests) == 2
    assert_nothing_private(caught.value, ["test-signature"], caplog.text)


@pytest.mark.parametrize(
    "response",
    [
        httpx.Response(403, content=b"not json"),
        httpx.Response(403, json=["email_above_quota"]),
        httpx.Response(403, json={"name": "invalid_permission"}),
    ],
)
async def test_an_unknown_refusal_is_not_permanent_and_its_body_is_dropped(
    response: httpx.Response, key: None
) -> None:
    server = Server(response)
    async with server.client() as http:
        with pytest.raises(PlatformError) as caught:
            await resend.connect(http).fetch("x")
    assert not isinstance(caught.value, Unfetchable)
    assert caught.value.code is None
