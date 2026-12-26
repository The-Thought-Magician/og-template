"""The common test every storage platform passes. Each one has a sample in samples/storage/.

A signed address holds a time and a signature, so the sample gives the address and which query
values it must have. A value ending in * is compared as a prefix.
"""

import json
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import httpx
import pytest
from samples import (
    FAULTS,
    assert_nothing_private,
    load_sample,
    platform,
    platform_names,
    private_settings,
    sample_names,
    use_settings,
)

from app.platforms import PlatformError
from app.platforms.gcp import read_account
from app.platforms.storage import Info, Storage, attachment
from app.platforms.storage.gcs import signed_url

FEATURE = "storage"
NAMES = platform_names(FEATURE)
KEY = "files/a b+ü.txt"
FILE_NAME = "report ü.txt"
LIFETIME = timedelta(minutes=10)
KEY_FILE = Path(__file__).parent / "test_only_rsa_key.pem"
TOKEN_URL = "https://oauth2.googleapis.com/token"

Operation = Callable[[Storage], Awaitable[object]]
CALLS: dict[str, Operation] = {
    "info": lambda storage: storage.info(KEY),
    "delete": lambda storage: storage.delete(KEY),
    "list": lambda storage: storage.keys("files/"),
}
ANSWERS = {"info": Info(11, "text/plain"), "delete": None, "list": [KEY]}


def settings_for(name: str, monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    sample = load_sample(FEATURE, name)
    account = Path("account.json")
    account.write_text(
        json.dumps(
            {
                "client_email": "test@test-project.iam.gserviceaccount.com",
                "private_key_id": "test-key-id",
                "private_key": KEY_FILE.read_text(),
                "token_uri": TOKEN_URL,
            }
        )
    )
    files = {"{key_file}": str(account), "{key_file_pem}": str(KEY_FILE)}
    sample["settings"] = {k: files.get(v, v) for k, v in sample["settings"].items()}
    use_settings(monkeypatch, sample)
    return sample


class Network:
    """A fake internet with one documented answer, or a failure the way `fault` says."""

    def __init__(self, response: dict[str, Any] | None, fault: str | None = None) -> None:
        self.response = response
        self.fault = fault
        self.requests: list[httpx.Request] = []

    def client(self) -> httpx.AsyncClient:
        return httpx.AsyncClient(transport=httpx.MockTransport(self._answer))

    def _answer(self, request: httpx.Request) -> httpx.Response:
        if str(request.url) == TOKEN_URL:
            return httpx.Response(200, json={"access_token": "test-token", "expires_in": 3600})
        self.requests.append(request)
        if self.fault == "timeout":
            raise httpx.ReadTimeout("timed out", request=request)
        if self.fault == "refused":
            raise httpx.ConnectError("connection refused", request=request)
        if self.fault == "4xx":
            return httpx.Response(400, text="test-secret files/a b")
        if self.fault == "5xx":
            return httpx.Response(500, text="test-secret files/a b")
        assert self.response is not None, "this operation needs no request"
        answer = self.response
        if "body" in answer:
            return httpx.Response(answer["status"], json=answer["body"])
        return httpx.Response(
            answer["status"], headers=answer.get("headers"), text=answer.get("text", "")
        )


def matches(actual: str, expected: str, what: str) -> None:
    if expected.endswith("*"):
        assert actual.startswith(expected[:-1]), what
    else:
        assert actual == expected, what


def assert_request(request: httpx.Request, documented: dict[str, Any]) -> None:
    assert request.method == documented["method"]
    assert str(request.url) == documented["url"]
    for name, expected in documented["headers"].items():
        matches(request.headers.get(name, "missing"), expected, name)
    if "body" in documented:
        body = json.loads(request.content)
        assert body.keys() == documented["body"].keys()
        for name, expected in documented["body"].items():
            matches(body[name], expected, name)


def assert_address(address: str, documented: dict[str, Any]) -> None:
    url = httpx.URL(address)
    assert address.partition("?")[0] == documented["address"]
    assert set(url.params) == set(documented["query"])
    for name, expected in documented["query"].items():
        matches(url.params[name], expected, name)


def test_every_platform_has_a_sample_and_every_sample_a_platform() -> None:
    assert sample_names(FEATURE) == NAMES


@pytest.mark.parametrize("name", NAMES)
def test_the_platform_names_the_page_its_sample_came_from(name: str) -> None:
    assert load_sample(FEATURE, name)["docs"].startswith("https://")
    assert platform(FEATURE, name).PLATFORM.docs.startswith("https://")


@pytest.mark.parametrize("name", NAMES)
async def test_upload_address(name: str, monkeypatch: pytest.MonkeyPatch) -> None:
    documented = settings_for(name, monkeypatch)["upload"]
    network = Network(documented.get("response"))
    async with network.client() as http:
        storage = platform(FEATURE, name).connect(http)
        upload = await storage.upload_address(KEY, 11, "text/plain", LIFETIME)
    assert upload.headers == documented["headers"]
    assert_address(upload.url, documented)
    if "request" in documented:
        [request] = network.requests
        assert_request(request, documented["request"])
    else:
        assert network.requests == []


@pytest.mark.parametrize("name", NAMES)
async def test_download_address_is_an_attachment(
    name: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    documented = settings_for(name, monkeypatch)["download"]
    network = Network(documented.get("response"))
    async with network.client() as http:
        storage = platform(FEATURE, name).connect(http)
        address = await storage.download_address(KEY, FILE_NAME, LIFETIME)
    assert_address(address, documented)
    if "request" in documented:
        [request] = network.requests
        assert_request(request, documented["request"])
    else:
        assert network.requests == []


@pytest.mark.parametrize("name", [n for n in NAMES if "region" in load_sample(FEATURE, n)])
async def test_signs_for_the_documented_region(name: str, monkeypatch: pytest.MonkeyPatch) -> None:
    sample = settings_for(name, monkeypatch)
    async with httpx.AsyncClient() as http:
        storage = platform(FEATURE, name).connect(http)
        upload = await storage.upload_address(KEY, 11, "text/plain", LIFETIME)
    credential = httpx.URL(upload.url).params["X-Amz-Credential"]
    assert credential.split("/")[2] == sample["region"]


@pytest.mark.parametrize("operation", CALLS)
@pytest.mark.parametrize("name", NAMES)
async def test_sends_exactly_the_documented_request(
    name: str, operation: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    documented = settings_for(name, monkeypatch)[operation]
    network = Network(documented["response"])
    async with network.client() as http:
        result = await CALLS[operation](platform(FEATURE, name).connect(http))
    assert result == ANSWERS[operation]
    [request] = network.requests
    assert_request(request, documented["request"])


async def upload_to(storage: Storage) -> object:
    return await storage.upload_address(KEY, 11, "text/plain", LIFETIME)


async def assert_fails(
    name: str,
    operation: Operation,
    network: Network,
    private: list[str],
    caplog: pytest.LogCaptureFixture,
) -> None:
    with pytest.raises(PlatformError) as caught:
        async with network.client() as http:
            await operation(platform(FEATURE, name).connect(http))
    assert caught.value.platform == platform(FEATURE, name).PLATFORM.name
    assert_nothing_private(caught.value, private, caplog.text)


@pytest.mark.parametrize("fault", FAULTS)
@pytest.mark.parametrize("operation", CALLS)
@pytest.mark.parametrize("name", NAMES)
async def test_failure_is_a_platform_error_with_nothing_private(
    name: str,
    operation: str,
    fault: str,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    private = [*private_settings(settings_for(name, monkeypatch)), "a b"]
    await assert_fails(name, CALLS[operation], Network(None, fault), private, caplog)


# Oracle makes its addresses by calling the service, so those calls can fail too.
@pytest.mark.parametrize("fault", FAULTS)
async def test_oracle_address_failure(
    fault: str, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    settings_for("oracle", monkeypatch)
    await assert_fails("oracle", upload_to, Network(None, fault), ["a b"], caplog)


@pytest.mark.parametrize("name", NAMES)
async def test_a_missing_object_has_no_info_and_deletes_quietly(
    name: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    settings_for(name, monkeypatch)
    network = Network({"status": 404})
    async with network.client() as http:
        storage = platform(FEATURE, name).connect(http)
        assert await storage.info(KEY) is None
        await storage.delete(KEY)


@pytest.mark.parametrize("name", NAMES)
async def test_an_unreadable_answer_is_a_platform_error(
    name: str, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    settings_for(name, monkeypatch)
    for operation in ("info", "list"):
        network = Network({"status": 200, "text": "<html>not what was asked for"})
        # An HTML page answers a HEAD without a length that can be read as the file's.
        if operation == "info":
            network.response = {"status": 200, "headers": {"content-length": "x"}}
        await assert_fails(name, CALLS[operation], network, ["a b"], caplog)


async def test_google_info_with_a_size_that_is_no_number(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    settings_for("gcs", monkeypatch)
    network = Network({"status": 200, "body": {"size": "many", "contentType": "text/plain"}})
    await assert_fails("gcs", CALLS["info"], network, ["a b"], caplog)


PAGES: dict[str, tuple[dict[str, Any], dict[str, Any], tuple[str, str]]] = {
    "s3": (
        {
            "status": 200,
            "text": "<ListBucketResult><Contents><Key>files/1</Key></Contents>"
            "<NextContinuationToken>a/b+c=</NextContinuationToken></ListBucketResult>",
        },
        {
            "status": 200,
            "text": "<ListBucketResult><Contents><Key>files/2</Key></Contents></ListBucketResult>",
        },
        ("continuation-token", "a/b+c="),
    ),
    "azure_blob": (
        {
            "status": 200,
            "text": "<EnumerationResults><Blobs><Blob><Name>files/1</Name></Blob></Blobs>"
            "<NextMarker>m+1</NextMarker></EnumerationResults>",
        },
        {
            "status": 200,
            "text": "<EnumerationResults><Blobs><Blob><Name>files/2</Name></Blob></Blobs>"
            "<NextMarker /></EnumerationResults>",
        },
        ("marker", "m+1"),
    ),
    "gcs": (
        {"status": 200, "body": {"items": [{"name": "files/1"}], "nextPageToken": "p+1"}},
        {"status": 200, "body": {"items": [{"name": "files/2"}]}},
        ("pageToken", "p+1"),
    ),
    "oracle": (
        {"status": 200, "body": {"objects": [{"name": "files/1"}], "nextStartWith": "files/2"}},
        {"status": 200, "body": {"objects": [{"name": "files/2"}]}},
        ("start", "files/2"),
    ),
}


@pytest.mark.parametrize("name", PAGES)
async def test_lists_every_page(name: str, monkeypatch: pytest.MonkeyPatch) -> None:
    settings_for(name, monkeypatch)
    first, second, (parameter, value) = PAGES[name]
    network = Network(first)
    async with httpx.AsyncClient(transport=httpx.MockTransport(network._answer)) as http:
        storage = platform(FEATURE, name).connect(http)

        def answer(request: httpx.Request) -> None:
            network.response = second if parameter in request.url.params else first

        async def choose(request: httpx.Request) -> None:
            answer(request)

        http.event_hooks = {"request": [choose]}
        assert await storage.keys("files/") == ["files/1", "files/2"]
    assert network.requests[-1].url.params[parameter] == value


def test_the_download_name_is_safe_in_a_header() -> None:
    assert attachment('a"b\\c\r\nd ü+.html') == (
        'attachment; filename="a_b_c__d _+.html"; '
        "filename*=UTF-8''a%22b%5Cc%0D%0Ad%20%C3%BC%2B.html"
    )


# google-cloud-storage generate_signed_url_v4, run once on 2026-12-26. It is not a dependency.
@pytest.mark.parametrize(
    ("method", "headers", "query", "signature"),
    [
        (
            "PUT",
            {"Content-Type": "text/plain", "x-goog-content-length-range": "11,11"},
            {},
            "b1d4eb8cf09f38005a96a1a4285a8d88901fdaefbbf702d93c6724ffe18edb18",
        ),
        (
            "GET",
            {},
            {
                "response-content-disposition": 'attachment; filename="a b.txt"; '
                "filename*=UTF-8''a%20b%2B%C3%BC.txt",
                "response-content-type": "application/octet-stream",
            },
            "90b543cbab518dd846a3ad5a2c90e418a2bbec31c82a33e134c44cc7192c47a1",
        ),
    ],
)
def test_signs_like_googles_own_library(
    method: str, headers: dict[str, str], query: dict[str, str], signature: str
) -> None:
    settings = {"client_email": "test@test-project.iam.gserviceaccount.com"}
    account = Path("account.json")
    account.write_text(
        json.dumps(
            settings
            | {"private_key_id": "k", "private_key": KEY_FILE.read_text(), "token_uri": TOKEN_URL}
        )
    )
    address = signed_url(
        method,
        "/test-bucket/files/a%20b%2B%C3%BC.bin",
        headers,
        query,
        read_account(str(account)),
        datetime(2026, 1, 2, 3, 4, 5, tzinfo=UTC),
        LIFETIME,
    )
    assert httpx.URL(address).params["X-Goog-Signature"].startswith(signature)
