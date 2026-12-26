"""The common test every queue platform passes. Each one has a sample in samples/queue/.

A sample names, for each operation, the requests its docs fix and the answers to fake.
"""

import json
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any

import httpx
import pytest
from samples import (
    FAULTS,
    assert_nothing_private,
    assert_request_matches,
    load_sample,
    platform,
    platform_names,
    private_settings,
    sample_names,
    use_settings,
)

from app.platforms import PlatformError
from app.platforms.queue import Queue, Received

FEATURE = "queue"
NAMES = platform_names(FEATURE)
KEY_FILE = Path(__file__).parent / "test_only_rsa_key.pem"
TOKEN_URL = "https://oauth2.googleapis.com/token"
BODIES = ["test body", "second body"]

OPERATIONS: dict[str, Callable[[Queue, Received], Awaitable[object]]] = {
    "send": lambda queue, _: queue.send(BODIES[0]),
    "send_many": lambda queue, _: queue.send_many(BODIES),
    "receive": lambda queue, _: queue.receive(2, wait=5, hold=300),
    "finish": lambda queue, taken: queue.finish(taken),
    "retry_later": lambda queue, taken: queue.retry_later(taken, 60),
}


def settings_for(
    name: str, monkeypatch: pytest.MonkeyPatch, feature: str = FEATURE
) -> dict[str, Any]:
    sample = load_sample(feature, name)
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
    """A fake internet that gives the documented answers in turn, or fails as `fault` says."""

    def __init__(self, calls: list[dict[str, Any]], fault: str | None = None) -> None:
        self.answers = [call["response"] for call in calls]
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
            return httpx.Response(400, text="test-secret test body")
        if self.fault == "5xx":
            return httpx.Response(500, text="test-secret test body")
        if self.fault == "unreadable":
            return httpx.Response(200, content=b"<html>test-secret</html>")
        answer = self.answers.pop(0)
        content = json.dumps(answer["body"]) if "body" in answer else answer.get("text", "")
        return httpx.Response(answer["status"], text=content, headers=answer.get("headers"))


def test_every_platform_has_a_sample() -> None:
    assert sample_names(FEATURE) == NAMES


@pytest.mark.parametrize("operation", OPERATIONS)
@pytest.mark.parametrize("name", NAMES)
async def test_requests_are_the_documented_ones(
    name: str, operation: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    sample = settings_for(name, monkeypatch)
    calls = sample["calls"][operation]
    network = Network(calls)
    taken = Received(**sample["received"])
    async with network.client() as http:
        result = await OPERATIONS[operation](platform(FEATURE, name).connect(http), taken)

    documented = [call["request"] for call in calls]
    assert len(network.requests) == len(documented)
    for request, expected in zip(network.requests, documented, strict=True):
        if "text" in expected:
            assert request.content.decode() == expected["text"]
            request = httpx.Request(request.method, request.url, headers=request.headers)
        assert_request_matches(request, expected)
    if operation == "receive":
        assert result == [taken]


@pytest.mark.parametrize("name", NAMES)
async def test_an_empty_queue_gives_nothing(name: str, monkeypatch: pytest.MonkeyPatch) -> None:
    sample = settings_for(name, monkeypatch)
    async with Network(sample["empty"]).client() as http:
        assert await platform(FEATURE, name).connect(http).receive(1, wait=0, hold=300) == []


# Only an operation that sends a request can fail.
SENDING = [(n, o) for n in NAMES for o in OPERATIONS if load_sample(FEATURE, n)["calls"][o]]


@pytest.mark.parametrize("fault", FAULTS)
@pytest.mark.parametrize(("name", "operation"), SENDING)
async def test_a_failure_is_a_platform_error_with_nothing_private(
    name: str,
    operation: str,
    fault: str,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    sample = settings_for(name, monkeypatch)
    private = [*private_settings(sample), "test-secret", "test body"]
    with pytest.raises(PlatformError) as caught:
        async with Network(sample["calls"][operation], fault).client() as http:
            queue = platform(FEATURE, name).connect(http)
            await OPERATIONS[operation](queue, Received(**sample["received"]))
    assert caught.value.platform == platform(FEATURE, name).PLATFORM.name
    assert_nothing_private(caught.value, private, caplog.text)


@pytest.mark.parametrize("name", NAMES)
async def test_an_answer_of_another_shape_is_a_platform_error(
    name: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    sample = settings_for(name, monkeypatch)
    async with Network(sample["calls"]["receive"], "unreadable").client() as http:
        with pytest.raises(PlatformError):
            await platform(FEATURE, name).connect(http).receive(2, wait=5, hold=300)


async def test_sqs_sends_ten_at_a_time(monkeypatch: pytest.MonkeyPatch) -> None:
    settings_for("sqs", monkeypatch)
    answers = [{"Successful": [{}] * count} for count in (10, 1)]
    network = Network([{"response": {"status": 200, "body": answer}} for answer in answers])
    async with network.client() as http:
        await platform(FEATURE, "sqs").connect(http).send_many(["x"] * 11)
    assert [len(json.loads(r.content)["Entries"]) for r in network.requests] == [10, 1]


async def test_sqs_reports_a_batch_entry_that_failed(monkeypatch: pytest.MonkeyPatch) -> None:
    settings_for("sqs", monkeypatch)
    failed = {"response": {"status": 200, "body": {"Failed": [{"Id": "0"}]}}}
    async with Network([failed]).client() as http:
        with pytest.raises(PlatformError):
            await platform(FEATURE, "sqs").connect(http).send_many(["x"])


async def test_service_bus_unlocks_for_a_retry_at_once(monkeypatch: pytest.MonkeyPatch) -> None:
    settings_for("service_bus", monkeypatch)
    network = Network([{"response": {"status": 200}}])
    async with network.client() as http:
        queue = platform(FEATURE, "service_bus").connect(http)
        await queue.retry_later(Received("x", "7/test-lock", 1), 0)
    [request] = network.requests
    assert request.method == "PUT"
    assert str(request.url).endswith("/jobs/messages/7/test-lock")


async def test_cloudflare_reports_a_refusal_with_a_good_status(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    settings_for("cloudflare", monkeypatch)
    refused = {"response": {"status": 200, "body": {"success": False}}}
    async with Network([refused]).client() as http:
        with pytest.raises(PlatformError):
            await platform(FEATURE, "cloudflare").connect(http).send("x")


@pytest.mark.parametrize(
    ("name", "body"),
    [
        ("sqs", {"Messages": [{}]}),
        ("cloudflare", {"success": True, "result": 1}),
        ("oracle", {}),
    ],
)
async def test_messages_without_their_fields_are_a_platform_error(
    name: str, body: dict[str, object], monkeypatch: pytest.MonkeyPatch
) -> None:
    settings_for(name, monkeypatch)
    async with Network([{"response": {"status": 200, "body": body}}]).client() as http:
        with pytest.raises(PlatformError):
            await platform(FEATURE, name).connect(http).receive(1, wait=0, hold=30)


async def test_service_bus_stops_at_the_number_asked_for(monkeypatch: pytest.MonkeyPatch) -> None:
    sample = settings_for("service_bus", monkeypatch)
    network = Network(sample["calls"]["receive"][:1])
    async with network.client() as http:
        queue = platform(FEATURE, "service_bus").connect(http)
        assert len(await queue.receive(1, wait=5, hold=30)) == 1
    assert len(network.requests) == 1
