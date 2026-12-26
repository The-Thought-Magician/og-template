"""The common test every secrets platform passes. Each one has a sample in samples/secrets/."""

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
from app.platforms.secrets import Secrets

FEATURE = "secrets"
NAMES = platform_names(FEATURE)


@pytest.fixture(autouse=True)
def google_account(empty_folder: None) -> None:
    key = (Path(__file__).parent / "test_only_rsa_key.pem").read_text()
    account = {
        "client_email": "secrets@project.iam.gserviceaccount.com",
        "private_key_id": "test-key-id",
        "private_key": key,
        "token_uri": "https://oauth2.googleapis.com/token",
    }
    Path("account.json").write_text(json.dumps(account))


def assert_requests_match(network: Script, calls: list[dict[str, Any]]) -> None:
    assert len(network.requests) == len(calls)
    for request, call in zip(network.requests, calls, strict=True):
        if call["request"]:
            assert_request_matches(request, call["request"])


async def ask(secrets: Secrets, sample: dict[str, Any], operation: str) -> object:
    if operation == "read":
        return await secrets.read(sample["secret"])
    return await secrets.names()


def test_every_platform_has_a_sample_and_every_sample_a_platform() -> None:
    assert sample_names(FEATURE) == NAMES


@pytest.mark.parametrize("operation", ["read", "list"])
@pytest.mark.parametrize("name", NAMES)
async def test_sends_exactly_the_documented_requests(
    name: str, operation: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    sample = load_sample(FEATURE, name)
    use_settings(monkeypatch, sample)
    network = Script(sample[operation], None, [])
    async with network.client() as http:
        found = await ask(platform(FEATURE, name).connect(http), sample, operation)
    assert_requests_match(network, sample[operation])
    assert found == (sample["value"] if operation == "read" else sample["names"])


@pytest.mark.parametrize("fault", FAULTS)
@pytest.mark.parametrize("operation", ["read", "list"])
@pytest.mark.parametrize("name", NAMES)
async def test_failure_is_a_platform_error_with_nothing_private(
    name: str,
    operation: str,
    fault: str,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    sample = load_sample(FEATURE, name)
    use_settings(monkeypatch, sample)
    private = [*private_settings(sample), sample["value"]]
    network = Script(sample[operation], fault, private)
    with pytest.raises(PlatformError) as caught:
        async with network.client() as http:
            await ask(platform(FEATURE, name).connect(http), sample, operation)
    if len(sample[operation]) == 1:
        assert caught.value.platform == platform(FEATURE, name).PLATFORM.name
    assert_nothing_private(caught.value, private, caplog.text)
