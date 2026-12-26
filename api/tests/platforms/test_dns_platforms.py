"""The common test every DNS platform passes. Each one has a sample in samples/dns/.

A sample holds the records its "list" calls answer with, and for an add, a change and a removal
the exact requests, reads and writes, that make them. No real DNS service is ever called.
"""

import json
from pathlib import Path
from typing import Any

import pytest
from samples import (
    FAULTS,
    Script,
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
from app.platforms.dns import Change, Dns, Record

FEATURE = "dns"
NAMES = platform_names(FEATURE)
OPERATIONS = ["add", "change", "remove"]
CASES = [(name, op) for name in NAMES for op in OPERATIONS if op in load_sample(FEATURE, name)]
READS = [(name, op) for name in NAMES for op in ["list", *OPERATIONS]]


@pytest.fixture(autouse=True)
def google_account(empty_folder: None) -> None:
    key = (Path(__file__).parent / "test_only_rsa_key.pem").read_text()
    account = {
        "client_email": "dns@project.iam.gserviceaccount.com",
        "private_key_id": "test-key-id",
        "private_key": key,
        "token_uri": "https://oauth2.googleapis.com/token",
    }
    Path("account.json").write_text(json.dumps(account))


def record(fields: list[Any] | None) -> Record | None:
    return Record(*fields) if fields else None


async def run(dns: Dns, sample: dict[str, Any], operation: str) -> list[Record]:
    if operation == "list":
        return await dns.records(sample["zone"])
    case = sample[operation]
    await dns.apply(sample["zone"], Change(record(case.get("before")), record(case.get("after"))))
    return []


def assert_requests_match(network: Script, calls: list[dict[str, Any]]) -> None:
    assert len(network.requests) == len(calls)
    for request, call in zip(network.requests, calls, strict=True):
        if call["request"]:
            assert_request_matches(request, call["request"])


def test_every_platform_has_a_sample_and_every_sample_a_platform() -> None:
    assert sample_names(FEATURE) == NAMES


@pytest.mark.parametrize("name", NAMES)
async def test_lists_records_with_the_documented_requests(
    name: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    sample = load_sample(FEATURE, name)
    use_settings(monkeypatch, sample)
    network = Script(sample["list"], None, [])
    async with network.client() as http:
        found = await run(platform(FEATURE, name).connect(http), sample, "list")
    assert_requests_match(network, sample["list"])
    assert found == [Record(*fields) for fields in sample["records"]]


@pytest.mark.parametrize(("name", "operation"), CASES)
async def test_sends_exactly_the_documented_requests(
    name: str, operation: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    sample = load_sample(FEATURE, name)
    use_settings(monkeypatch, sample)
    calls = sample[operation]["calls"]
    network = Script(calls, None, [])
    async with network.client() as http:
        await run(platform(FEATURE, name).connect(http), sample, operation)
    assert_requests_match(network, calls)


@pytest.mark.parametrize("fault", FAULTS)
@pytest.mark.parametrize("name", NAMES)
async def test_failure_is_a_platform_error_with_nothing_private(
    name: str, fault: str, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    sample = load_sample(FEATURE, name)
    use_settings(monkeypatch, sample)
    private = private_settings(sample)
    network = Script(sample["list"], fault, private)
    with pytest.raises(PlatformError) as caught:
        async with network.client() as http:
            await platform(FEATURE, name).connect(http).records(sample["zone"])
    if len(sample["list"]) == 1:
        assert caught.value.platform == platform(FEATURE, name).PLATFORM.name
    assert_nothing_private(caught.value, private, caplog.text)
