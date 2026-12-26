"""The common test of the sign-in platforms that have a sample in samples/signin/."""

from urllib.parse import parse_qs, urlsplit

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
from app.platforms.oidc import https_base
from app.platforms.signin import Provider

FEATURE = "signin"
CODE, VERIFIER, REDIRECT = "test-code", "test-verifier", "https://app.test/callback"
NAMES = sample_names(FEATURE)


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


def test_every_sample_has_a_platform() -> None:
    assert set(NAMES) <= set(platform_names(FEATURE))


@pytest.mark.parametrize("name", NAMES)
async def test_sends_the_documented_requests_and_reads_the_verified_flag(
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
    assert profile.email_verified is sample["email_verified"]


@pytest.mark.parametrize("name", NAMES)
def test_authorize_url_asks_for_openid_email_with_pkce(
    name: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    url = urlsplit(provider(name, monkeypatch).authorize_url("state-1", "challenge-1", REDIRECT))
    assert url.path.endswith("/authorize")
    query = {key: values[0] for key, values in parse_qs(url.query).items()}
    assert query == {
        "response_type": "code",
        "client_id": "test-id",
        "redirect_uri": REDIRECT,
        "scope": "openid email",
        "state": "state-1",
        "code_challenge": "challenge-1",
        "code_challenge_method": "S256",
    }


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
@pytest.mark.parametrize(
    "claims",
    [
        {"sub": "test-user-id", "email": "john.doe@example.com", "email_verified": False},
        {"sub": "test-user-id", "email": "john.doe@example.com"},
    ],
)
async def test_only_a_real_true_verifies_the_email(
    name: str, claims: dict[str, object], monkeypatch: pytest.MonkeyPatch
) -> None:
    sample = load_sample(FEATURE, name)
    found = provider(name, monkeypatch)
    calls = [{"response": sample["response"]}, {"response": {"status": 200, "body": claims}}]
    network = Script(calls, None, [])
    async with network.client() as http:
        profile = await found.profile(http, CODE, VERIFIER, REDIRECT)
    assert (profile.email, profile.email_verified) == ("", False)


@pytest.mark.parametrize("claim", ["true", 1])
async def test_something_like_true_is_refused(
    claim: object, monkeypatch: pytest.MonkeyPatch
) -> None:
    found = provider("okta", monkeypatch)
    claims = {"sub": "test-user-id", "email": "john.doe@example.com", "email_verified": claim}
    calls = [
        {"response": load_sample(FEATURE, "okta")["response"]},
        {"response": {"status": 200, "body": claims}},
    ]
    with pytest.raises(PlatformError):
        async with Script(calls, None, []).client() as http:
            await found.profile(http, CODE, VERIFIER, REDIRECT)


def test_a_server_address_must_be_https_or_localhost() -> None:
    assert https_base("https://sso.example.com/") == "https://sso.example.com"
    assert https_base("http://localhost:8080") == "http://localhost:8080"
    for value in (
        "http://sso.example.com",
        "ftp://sso.example.com",
        "https://",
        "http://localhost.example.com",
        "http://localhost@sso.example.com",
    ):
        with pytest.raises(ValueError, match="must use https"):
            https_base(value)
