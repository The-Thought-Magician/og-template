"""The common test of the sign-in platforms that have a sample in samples/signin/."""

import copy
from typing import Any
from urllib.parse import parse_qsl, urlsplit

import pytest
from samples import (
    FAULTS,
    Script,
    assert_nothing_private,
    assert_request_matches,
    load_sample,
    platform_names,
    private_settings,
    sample_names,
    use_settings,
)

from app.platforms import PlatformError, load
from app.platforms.signin import Profile, Provider

FEATURE = "signin"
CODE, VERIFIER, REDIRECT = "test-code", "test-verifier", "https://app.test/callback"
NAMES = sample_names(FEATURE)
# Written before the common test, each with its own tests in tests/.
OWN_TESTS = {"github", "google"}


def provider(name: str, monkeypatch: pytest.MonkeyPatch) -> Provider:
    sample = load_sample(FEATURE, name)
    use_settings(monkeypatch, sample)
    found = load(FEATURE, name).connect(name)
    assert found is not None
    return found


def script_for(name: str, fault: str | None, private: list[str]) -> Script:
    sample = load_sample(FEATURE, name)
    calls = [{"response": sample["response"]}, {"response": sample["userinfo"]["response"]}]
    return Script(calls, fault, private)


async def profile_with(name: str, path: str, value: object, mp: pytest.MonkeyPatch) -> Profile:
    """The profile read from the sample's answer with one field changed. None removes it."""
    sample = copy.deepcopy(load_sample(FEATURE, name))
    found = provider(name, mp)
    at: dict[str, Any] = sample["userinfo"]["response"]["body"]
    *parents, key = path.split(".")
    for parent in parents:
        at = at[parent]
    if value is None:
        del at[key]
    else:
        at[key] = value
    calls = [{"response": sample["response"]}, {"response": sample["userinfo"]["response"]}]
    async with Script(calls, None, []).client() as http:
        return await found.profile(http, CODE, VERIFIER, REDIRECT)


def test_every_platform_has_a_sample_and_every_sample_a_platform() -> None:
    assert set(NAMES) | OWN_TESTS == set(platform_names(FEATURE))


@pytest.mark.parametrize("name", NAMES)
async def test_sends_the_documented_requests_and_reads_the_profile(
    name: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    sample = load_sample(FEATURE, name)
    found = provider(name, monkeypatch)
    network = script_for(name, None, [])
    async with network.client() as http:
        profile = await found.profile(http, CODE, VERIFIER, REDIRECT)
    token_request, userinfo_request = network.requests
    assert_request_matches(token_request, sample["request"])
    assert_request_matches(userinfo_request, sample["userinfo"]["request"])
    assert profile == Profile(**sample["profile"], email_verified=True)


@pytest.mark.parametrize("name", NAMES)
def test_authorize_url_is_the_documented_one(name: str, monkeypatch: pytest.MonkeyPatch) -> None:
    sent = urlsplit(provider(name, monkeypatch).authorize_url("state-1", "challenge-1", REDIRECT))
    documented = urlsplit(load_sample(FEATURE, name)["authorize_url"])
    assert sent[:3] == documented[:3]
    assert dict(parse_qsl(sent.query)) == dict(parse_qsl(documented.query))


@pytest.mark.parametrize("fault", FAULTS)
@pytest.mark.parametrize("name", NAMES)
async def test_failure_is_a_platform_error_with_nothing_private(
    name: str, fault: str, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    sample = load_sample(FEATURE, name)
    found = provider(name, monkeypatch)
    private = private_settings(sample)
    network = script_for(name, fault, private)
    with pytest.raises(PlatformError) as caught:
        async with network.client() as http:
            await found.profile(http, CODE, VERIFIER, REDIRECT)
    assert caught.value.platform == found.id
    assert_nothing_private(caught.value, private, caplog.text)


@pytest.mark.parametrize("name", NAMES)
@pytest.mark.parametrize("value", [False, None])
async def test_only_a_real_true_verifies_the_email(
    name: str, value: bool | None, monkeypatch: pytest.MonkeyPatch
) -> None:
    field = load_sample(FEATURE, name)["verified_field"]
    profile = await profile_with(name, field, value, monkeypatch)
    assert (profile.email, profile.email_verified) == ("", False)


@pytest.mark.parametrize("name", NAMES)
@pytest.mark.parametrize("claim", ["true", 1])
async def test_something_like_true_is_refused(
    name: str, claim: object, monkeypatch: pytest.MonkeyPatch
) -> None:
    field = load_sample(FEATURE, name)["verified_field"]
    with pytest.raises(PlatformError):
        await profile_with(name, field, claim, monkeypatch)


@pytest.mark.parametrize("name", NAMES)
async def test_an_answer_without_a_subject_is_refused(
    name: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    field = load_sample(FEATURE, name)["subject_field"]
    with pytest.raises(PlatformError):
        await profile_with(name, field, None, monkeypatch)


async def test_a_numeric_subject_is_kept_as_text(monkeypatch: pytest.MonkeyPatch) -> None:
    profile = await profile_with("kakao", "id", 1234567890, monkeypatch)
    assert profile.subject == "1234567890"


async def test_a_kakao_address_that_is_no_longer_valid_does_not_count(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    profile = await profile_with("kakao", "kakao_account.is_email_valid", False, monkeypatch)
    assert profile.email_verified is False


async def test_a_field_of_another_shape_is_refused(monkeypatch: pytest.MonkeyPatch) -> None:
    with pytest.raises(PlatformError):
        await profile_with("patreon", "data", "nothing", monkeypatch)
