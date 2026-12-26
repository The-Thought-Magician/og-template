"""The common test of each devops feature: deploys, pipelines, registries, repositories, cdn,
uptime and metrics. Each platform has a sample in samples/<feature>/.

A sample holds, for every operation, the requests exactly as the docs give them with the answers
to fake, and under "returns" what the operation then gives back. An operation a platform does not
have is left out of its sample, so a missing feature is stated in both places.
"""

import dataclasses
import json
import logging
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import httpx
import pytest
from cryptography.hazmat.primitives import serialization
from samples import (
    FAULTS,
    Network,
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
from app.platforms.deploys import Deployer, Rollbacker
from app.platforms.metrics import Point

COMMIT = "0123456789abcdef0123456789abcdef01234567"
IMAGE = "registry.example.com/team/app:2"

CHECKED = "https://shop.example.com/health"
NOW = datetime(2026, 1, 2, 3, 4, 5, tzinfo=UTC)
STARTED = datetime(2026, 1, 2, 3, 0, 0, tzinfo=UTC)
ROUTE = {"route": "/api/files/{id}", "instance": "web-1"}
POINTS = [
    Point("http_request_seconds_count", "counter", 3.0, 1.0, NOW, STARTED, ROUTE),
    Point("app_up", "gauge", 1.0, 1.0, NOW, STARTED, {"instance": "web-1"}),
]

Operation = Callable[[Any, dict[str, Any]], Awaitable[object]]


def _start(deployer: Deployer, sample: dict[str, Any]) -> Awaitable[object]:
    return deployer.start(COMMIT if deployer.takes == "commit" else IMAGE)


FEATURES: dict[str, dict[str, Operation]] = {
    "deploys": {
        "start": _start,
        "state": lambda p, s: p.state(s["id"]),
        "rollback": lambda p, s: p.rollback(s["id"]),
    },
    "pipelines": {
        "start": lambda p, s: p.start("release/1"),
        "state": lambda p, s: p.state(s["id"]),
    },
    "registries": {"tags": lambda p, s: p.tags("team/shop")},
    "repositories": {"latest_commit": lambda p, s: p.latest_commit("release/1")},
    "cdn": {
        "purge": lambda p, s: p.purge(
            ["https://shop.example.com/a.css", "https://shop.example.com/img/b.png"]
        )
    },
    "uptime": {
        "create": lambda p, s: p.create(CHECKED, "shop"),
        "checks": lambda p, s: p.checks(),
        "remove": lambda p, s: p.remove(s["id"]),
    },
    "metrics": {"send": lambda p, s: p.send(POINTS)},
}
# Operations that some platforms lack, and the protocol that says a platform has one.
OPTIONAL: dict[tuple[str, str], type] = {("deploys", "rollback"): Rollbacker}

PLATFORMS = [(feature, name) for feature in FEATURES for name in platform_names(feature)]
CASES = [
    (feature, name, operation)
    for feature, name in PLATFORMS
    for operation in FEATURES[feature]
    if operation in load_sample(feature, name)["calls"]
]


class Answers(Network):
    """Answers each request with the next response, and fails from request `failing` on."""

    def __init__(
        self, calls: list[dict[str, Any]], fault: str | None, private: list[str], failing: int = 0
    ) -> None:
        super().__init__({"response": None}, None, private)
        self.calls = calls
        self.later_fault = fault
        self.failing = failing

    def _answer(self, request: httpx.Request) -> httpx.Response:
        number = len(self.requests)
        self.response = self.calls[number]["response"]
        self.fault = self.later_fault if number >= self.failing else None
        return super()._answer(request)

    def _success(self) -> httpx.Response:
        if "body" not in self.response and "text" not in self.response:
            return httpx.Response(self.response["status"], headers=self.response.get("headers"))
        answer = super()._success()
        answer.headers.update(self.response.get("headers", {}))
        return answer


@pytest.fixture(autouse=True)
def google_account(empty_folder: None) -> None:
    key = (Path(__file__).parent / "test_only_rsa_key.pem").read_bytes()
    serialization.load_pem_private_key(key, None)
    account = {
        "client_email": "deploys@project.iam.gserviceaccount.com",
        "private_key_id": "test-key-id",
        "private_key": key.decode(),
        "token_uri": "https://oauth2.googleapis.com/token",
    }
    Path("account.json").write_text(json.dumps(account))


def plain(value: object) -> object:
    if dataclasses.is_dataclass(value) and not isinstance(value, type):
        return dataclasses.asdict(value)
    if isinstance(value, list):
        return [plain(item) for item in value]
    return value


async def act(
    feature: str, name: str, operation: str, network: Network, sample: dict[str, Any]
) -> object:
    async with network.client() as http:
        connected = platform(feature, name).connect(http)
        return await FEATURES[feature][operation](connected, sample)


@pytest.mark.parametrize("feature", FEATURES)
def test_every_platform_has_a_sample_and_every_sample_a_platform(feature: str) -> None:
    assert sample_names(feature) == platform_names(feature)


@pytest.mark.parametrize(("feature", "name"), PLATFORMS)
async def test_an_operation_is_offered_only_where_the_sample_shows_it(
    feature: str, name: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    sample = load_sample(feature, name)
    use_settings(monkeypatch, sample)
    async with Network({"response": None}, None, []).client() as http:
        connected = platform(feature, name).connect(http)
    for operation in FEATURES[feature]:
        protocol = OPTIONAL.get((feature, operation))
        has = isinstance(connected, protocol) if protocol else True
        assert has == (operation in sample["calls"]), operation


@pytest.mark.parametrize(("feature", "name", "operation"), CASES)
async def test_sends_exactly_the_documented_requests_and_reads_the_answer(
    feature: str, name: str, operation: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    sample = load_sample(feature, name)
    use_settings(monkeypatch, sample)
    calls = sample["calls"][operation]
    network = Answers(calls, None, [])
    result = await act(feature, name, operation, network, sample)
    assert len(network.requests) == len(calls)
    for request, call in zip(network.requests, calls, strict=True):
        # A token exchange has its own test.
        if call["request"]:
            assert_request_matches(request, call["request"])
    assert plain(result) == sample["returns"][operation]


@pytest.mark.parametrize("fault", [*FAULTS, "unreadable"])
@pytest.mark.parametrize(("feature", "name", "operation"), CASES)
async def test_failure_is_a_platform_error_with_nothing_private(
    feature: str,
    name: str,
    operation: str,
    fault: str,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    sample = load_sample(feature, name)
    use_settings(monkeypatch, sample)
    calls = sample["calls"][operation]
    private = private_settings(sample)
    # At DEBUG, so that a key in a logged address would show. hide_addresses is what stops it.
    caplog.set_level(logging.DEBUG)
    logging.getLogger("httpx").setLevel(logging.NOTSET)
    # An unreadable answer only matters where the last answer is read.
    last = len(calls) - 1
    if fault == "unreadable" and "body" not in calls[last]["response"]:
        return
    for failing in range(last, last + 1) if fault == "unreadable" else range(last + 1):
        network = Answers(calls, fault, private, failing)
        with pytest.raises(PlatformError) as caught:
            await act(feature, name, operation, network, sample)
        if calls[failing]["request"]:
            assert caught.value.platform == platform(feature, name).PLATFORM.name
        assert_nothing_private(caught.value, private, caplog.text)
