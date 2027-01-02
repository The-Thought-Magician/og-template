"""The common test every push platform passes. Each one has a sample in samples/push/."""

import json
from pathlib import Path
from typing import Any

import httpx
import pytest
from samples import (
    FAULTS,
    Script,
    assert_nothing_private,
    assert_request_matches,
    body_of,
    load_sample,
    platform,
    platform_names,
    private_settings,
    sample_names,
    use_settings,
)

from app.platforms import PlatformError
from app.platforms.push import Notification, Pusher

FEATURE = "push"
NOTIFICATION = Notification(
    to="test-recipient", title="Test title", text="Test text", link="https://app.test/page"
)
PRIVATE = [NOTIFICATION.to, NOTIFICATION.title, NOTIFICATION.text, NOTIFICATION.link]
NAMES = platform_names(FEATURE)
KEY_FILE = Path(__file__).parent / "test_only_rsa_key.pem"


@pytest.fixture(autouse=True)
def google_account() -> None:
    """A made-up service account, in the folder that the test runs in."""
    account = {
        "client_email": "test@example.com",
        "private_key_id": "test-key-id",
        "token_uri": "https://oauth2.googleapis.com/token",
        "private_key": KEY_FILE.read_text(),
    }
    Path("test-account.json").write_text(json.dumps(account))


def pusher(name: str, http: httpx.AsyncClient) -> Pusher:
    return platform(FEATURE, name).connect(http)


def test_every_platform_has_a_sample_and_every_sample_a_platform() -> None:
    assert sample_names(FEATURE) == NAMES


@pytest.mark.parametrize("name", NAMES)
async def test_send_makes_the_documented_requests(
    name: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    sample = load_sample(FEATURE, name)
    use_settings(monkeypatch, sample)
    network = Script(sample["calls"], None, [])
    async with network.client() as http:
        await pusher(name, http).send(NOTIFICATION)
    assert len(network.requests) == len(sample["calls"])
    for request, call in zip(network.requests, sample["calls"], strict=True):
        assert NOTIFICATION.to not in str(request.url)
        documented: dict[str, Any] = call["request"]
        if "assertion" in (documented["body"] or {}):
            sent = body_of(request)
            assert isinstance(sent, dict)
            documented = documented | {
                "body": documented["body"] | {"assertion": sent["assertion"]}
            }
        assert_request_matches(request, documented)


async def run(name: str, network: Script) -> None:
    async with network.client() as http:
        await pusher(name, http).send(NOTIFICATION)


# The answer of these to a publish says nothing that has to be read.
UNREAD_ANSWERS = ["pusher_beams"]


@pytest.mark.parametrize("fault", [*FAULTS, "unreadable"])
@pytest.mark.parametrize("name", NAMES)
async def test_failure_is_a_platform_error_with_nothing_private(
    name: str, fault: str, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    if fault == "unreadable" and name in UNREAD_ANSWERS:
        return
    sample = load_sample(FEATURE, name)
    use_settings(monkeypatch, sample)
    private = [*private_settings(sample), *PRIVATE]
    with pytest.raises(PlatformError) as caught:
        await run(name, Script(sample["calls"], fault, private))
    expected = platform(FEATURE, name).PLATFORM.name
    # The token exchange of a Google service is named for Google.
    assert caught.value.platform in (expected, "Google Cloud")
    assert_nothing_private(caught.value, private, caplog.text)


@pytest.mark.parametrize(
    "name", [name for name in NAMES if "refused_inside" in load_sample(FEATURE, name)]
)
async def test_a_refusal_inside_a_good_answer_is_an_error(
    name: str, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    sample = load_sample(FEATURE, name)
    use_settings(monkeypatch, sample)
    refused = sample["refused_inside"]
    with pytest.raises(PlatformError) as caught:
        await run(name, Script([{"response": refused}], None, []))
    assert caught.value.code == refused.get("code")
    assert_nothing_private(caught.value, PRIVATE, caplog.text)


async def test_optional_tokens_are_left_out(monkeypatch: pytest.MonkeyPatch) -> None:
    for name, setting in (("ntfy", "NTFY_TOKEN"), ("expo", "EXPO_ACCESS_TOKEN")):
        sample = load_sample(FEATURE, name)
        monkeypatch.delenv(setting, raising=False)
        network = Script(sample["calls"], None, [])
        await run(name, network)
        assert "authorization" not in network.requests[0].headers


async def test_expo_sends_its_access_token_when_set(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("EXPO_ACCESS_TOKEN", "test-token")
    network = Script(load_sample(FEATURE, "expo")["calls"], None, [])
    await run("expo", network)
    assert network.requests[0].headers["authorization"] == "Bearer test-token"


@pytest.mark.parametrize("name", ["novu", "ntfy"])
async def test_an_address_from_a_setting_must_be_https(
    name: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    use_settings(monkeypatch, load_sample(FEATURE, name))
    monkeypatch.setenv(f"{name.upper()}_URL", "http://push.example.com")
    async with httpx.AsyncClient() as http:
        with pytest.raises(ValueError, match="must use https"):
            pusher(name, http)
