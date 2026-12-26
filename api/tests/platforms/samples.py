"""Shared test code for the HTTP platforms of every feature.

Each platform's sample lives in samples/<feature>/<name>.json. It holds the settings, the exact
request from the platform's docs page with our values, and the response to fake. A feature with
several operations holds named requests and responses under "calls".
"""

import json
import re
import traceback
from importlib import import_module
from pathlib import Path
from types import ModuleType
from typing import Any
from urllib.parse import parse_qs

import httpx
import pytest

from app.platforms import PlatformError
from app.platforms.email import Email
from app.platforms.sms import Sms

SAMPLES = Path(__file__).parent / "samples"
FAULTS = ["4xx", "5xx", "timeout", "refused"]


def platform_names(feature: str) -> list[str]:
    """Every file of the feature that has a PLATFORM, so a platform needs a sample."""
    package = import_module(f"app.platforms.{feature}")
    names = []
    for path in Path(package.__file__ or "").parent.glob("*.py"):
        if path.stem == "__init__":
            continue
        module = import_module(f"app.platforms.{feature}.{path.stem}")
        if getattr(module, "PLATFORM", None) is not None:
            names.append(path.stem)
    return sorted(names)


def sample_names(feature: str) -> list[str]:
    return sorted(path.stem for path in (SAMPLES / feature).glob("*.json"))


def load_sample(feature: str, name: str) -> dict[str, Any]:
    loaded: dict[str, Any] = json.loads((SAMPLES / feature / f"{name}.json").read_text())
    return loaded


def private_settings(sample: dict[str, Any]) -> list[str]:
    """The settings that are secrets by name. Other settings, such as a domain, are not private."""
    return [v for k, v in sample["settings"].items() if re.search("KEY|SECRET|PASSWORD|TOKEN", k)]


def use_settings(monkeypatch: pytest.MonkeyPatch, sample: dict[str, Any]) -> None:
    for key, value in sample["settings"].items():
        monkeypatch.setenv(key, value)


class Network:
    """A fake internet. It answers with the sample's response, or fails the way `fault` says."""

    def __init__(self, sample: dict[str, Any], fault: str | None, private: list[str]) -> None:
        self.response = sample["response"]
        self.fault = fault
        self.private = private
        self.requests: list[httpx.Request] = []

    def client(self) -> httpx.AsyncClient:
        return httpx.AsyncClient(transport=httpx.MockTransport(self._answer))

    def _answer(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        if self.fault == "timeout":
            raise httpx.ReadTimeout("timed out", request=request)
        if self.fault == "refused":
            raise httpx.ConnectError("connection refused", request=request)
        if self.fault == "4xx":
            return httpx.Response(400, json={"error": self.private})
        if self.fault == "5xx":
            return httpx.Response(500, json={"error": self.private})
        if self.fault == "unreadable":
            return httpx.Response(self.response["status"], content=b"<html>not json</html>")
        return self._success()

    def _success(self) -> httpx.Response:
        if "lines" in self.response:
            text = "".join(f"{line}\n" for line in self.response["lines"])
            return httpx.Response(self.response["status"], content=text.encode())
        return httpx.Response(self.response["status"], json=self.response["body"])


class Script(Network):
    """For an operation that sends several requests: each gets the next response."""

    def __init__(self, calls: list[dict[str, Any]], fault: str | None, private: list[str]) -> None:
        first = calls[0]["response"] if calls else None
        super().__init__({"response": first}, fault, private)
        self.responses = [call["response"] for call in calls]

    def _success(self) -> httpx.Response:
        self.response = self.responses.pop(0)
        return super()._success()


def body_of(request: httpx.Request) -> object:
    if not request.content:
        return None
    if request.headers["content-type"].startswith("application/x-www-form-urlencoded"):
        return {key: values[0] for key, values in parse_qs(request.content.decode()).items()}
    return json.loads(request.content)


def assert_request_matches(request: httpx.Request, documented: dict[str, Any]) -> None:
    """Compare everything the docs fix. A header value ending in * is compared as a prefix."""
    assert request.method == documented["method"]
    assert str(request.url) == documented["url"]
    for name, expected in documented["headers"].items():
        actual = request.headers.get(name)
        assert actual is not None, f"missing header {name}"
        if expected.endswith("*"):
            assert actual.startswith(expected[:-1]), name
        else:
            assert actual == expected, name
    assert body_of(request) == documented["body"]


def assert_nothing_private(error: BaseException, private: list[str], logs: str) -> None:
    """The error, its causes, and the log text must not hold a key, an address or a body."""
    shown = " ".join([str(error), repr(error), logs, "".join(traceback.format_exception(error))])
    for value in private:
        assert value not in shown


def platform(feature: str, name: str) -> ModuleType:
    return import_module(f"app.platforms.{feature}.{name}")


async def check_request(
    feature: str,
    name: str,
    message: Email | Sms,
    private: list[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The one request a platform makes for a message is the request in its sample."""
    sample = load_sample(feature, name)
    use_settings(monkeypatch, sample)
    network = Network(sample, None, private)
    async with network.client() as http:
        await platform(feature, name).connect(http).send(message)
    [request] = network.requests
    assert_request_matches(request, sample["request"])


async def check_failure(
    feature: str,
    name: str,
    message: Email | Sms,
    fault: str,
    private: list[str],
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """A refused or broken call is a PlatformError that holds nothing private."""
    sample = load_sample(feature, name)
    use_settings(monkeypatch, sample)
    private = [*private_settings(sample), *private]
    network = Network(sample, fault, private)
    with pytest.raises(PlatformError) as caught:
        async with network.client() as http:
            await platform(feature, name).connect(http).send(message)
    assert caught.value.platform == platform(feature, name).PLATFORM.name
    assert_nothing_private(caught.value, private, caplog.text)
