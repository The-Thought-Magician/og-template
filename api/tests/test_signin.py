from collections.abc import Callable
from urllib.parse import parse_qs, urlsplit

import httpx
import pytest
from fastapi import FastAPI
from httpx import AsyncClient

from app import oauth
from app.platforms import PlatformError, load
from app.platforms.signin import github, google

# Sample answers, each with the page it comes from. Tokens are obvious fakes.
# Google OpenID Connect page (https://developers.google.com/identity/openid-connect/openid-connect):
#   the sample email jsmith@example.com with email_verified "true". No userinfo sample is printed
#   there, so the userinfo body below uses the documented claims sub, email and email_verified.
# GitHub emails page (https://docs.github.com/en/rest/users/emails), GET /user/emails sample.
# GitHub users page (https://docs.github.com/en/rest/users/users), GET /user: login octocat, id 1.
GOOGLE_SAMPLE_EMAIL = "jsmith@example.com"
GITHUB_SAMPLE_EMAIL = "octocat@github.com"
GITHUB_EMAILS_SAMPLE = [
    {"email": GITHUB_SAMPLE_EMAIL, "primary": True, "verified": True, "visibility": "private"}
]
Handler = Callable[[httpx.Request], httpx.Response]


def client_with(handler: Handler) -> httpx.AsyncClient:
    return httpx.AsyncClient(transport=httpx.MockTransport(handler))


def answer(body: object, status: int = 200) -> httpx.Response:
    return httpx.Response(status, json=body)


def set_provider_env(
    monkeypatch: pytest.MonkeyPatch, prefix: str, client_id: str, client_secret: str
) -> None:
    monkeypatch.setenv(f"{prefix}_CLIENT_ID", client_id)
    monkeypatch.setenv(f"{prefix}_CLIENT_SECRET", client_secret)


def test_load_finds_a_platform_file_by_name() -> None:
    assert load("signin", "github").PLATFORM.name == "GitHub"


@pytest.mark.parametrize("name", ["missing", "../auth", "Github"])
def test_load_refuses_unknown_or_unsafe_names(name: str) -> None:
    with pytest.raises(ValueError, match="There is no signin platform called"):
        load("signin", name)


def test_google_authorize_url_asks_for_openid_email_with_pkce() -> None:
    url = google.Google("google", "test-id", "test-secret").authorize_url(
        "state-1", "challenge-1", "https://app.test/api/auth/oauth/google/callback"
    )

    parts = urlsplit(url)
    assert f"{parts.scheme}://{parts.netloc}{parts.path}" == google.AUTHORIZE_URL
    assert {key: values[0] for key, values in parse_qs(parts.query).items()} == {
        "response_type": "code",
        "client_id": "test-id",
        "redirect_uri": "https://app.test/api/auth/oauth/google/callback",
        "scope": "openid email",
        "state": "state-1",
        "code_challenge": "challenge-1",
        "code_challenge_method": "S256",
    }


async def test_google_reads_the_profile_over_the_userinfo_endpoint() -> None:
    seen: list[httpx.Request] = []

    def handle(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        if request.url == google.TOKEN_URL:
            return answer({"access_token": "test-access", "token_type": "Bearer"})
        return answer(
            {
                "sub": "10769150350006150715113",
                "email": GOOGLE_SAMPLE_EMAIL,
                "email_verified": "true",
            }
        )

    async with client_with(handle) as http:
        profile = await google.Google("google", "test-id", "test-secret").profile(
            http, "4/test-code", "test-verifier", "https://app.test/cb"
        )

    assert profile.subject == "10769150350006150715113"
    assert profile.email == GOOGLE_SAMPLE_EMAIL
    assert profile.email_verified is True
    token_form = dict(parse_qs(seen[0].content.decode()))
    assert token_form["code_verifier"] == ["test-verifier"]
    assert token_form["grant_type"] == ["authorization_code"]
    assert seen[1].headers["Authorization"] == "Bearer test-access"


async def test_google_unverified_email_is_reported() -> None:
    def handle(request: httpx.Request) -> httpx.Response:
        if request.url == google.TOKEN_URL:
            return answer({"access_token": "test-access"})
        return answer({"sub": "1", "email": "Jsmith@Example.com", "email_verified": False})

    async with client_with(handle) as http:
        profile = await google.Google("google", "test-id", "test-secret").profile(
            http, "c", "v", "r"
        )

    assert (profile.email, profile.email_verified) == ("jsmith@example.com", False)


@pytest.mark.parametrize(
    "handle",
    [
        lambda _: httpx.Response(400, json={"error": "invalid_grant"}),
        lambda _: httpx.Response(200, text="not json"),
        lambda _: answer({"token_type": "Bearer"}),
    ],
)
async def test_google_bad_token_answers_are_platform_errors(handle: Handler) -> None:
    async with client_with(handle) as http:
        with pytest.raises(PlatformError) as raised:
            await google.Google("google", "test-id", "test-secret").profile(http, "c", "v", "r")
    assert raised.value.platform == "google"


async def test_google_userinfo_failure_keeps_the_status() -> None:
    def handle(request: httpx.Request) -> httpx.Response:
        if request.url == google.TOKEN_URL:
            return answer({"access_token": "test-access"})
        return httpx.Response(503)

    async with client_with(handle) as http:
        with pytest.raises(PlatformError) as raised:
            await google.Google("google", "test-id", "test-secret").profile(http, "c", "v", "r")
    assert raised.value.http_status == 503


async def test_google_network_failure_is_a_platform_error() -> None:
    def handle(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("no network", request=request)

    async with client_with(handle) as http:
        with pytest.raises(PlatformError) as raised:
            await google.Google("google", "test-id", "test-secret").profile(http, "c", "v", "r")
    assert raised.value.platform == "google"


def test_github_authorize_url_asks_for_user_email_with_pkce() -> None:
    url = github.Github("github", "test-id", "test-secret").authorize_url(
        "state-1", "challenge-1", "https://app.test/cb"
    )

    parts = urlsplit(url)
    assert f"{parts.scheme}://{parts.netloc}{parts.path}" == github.AUTHORIZE_URL
    query = {key: values[0] for key, values in parse_qs(parts.query).items()}
    assert query["scope"] == "user:email"
    assert (query["code_challenge"], query["code_challenge_method"]) == ("challenge-1", "S256")


def github_handler(emails: object, user: object | None = None) -> Handler:
    def handle(request: httpx.Request) -> httpx.Response:
        if request.url == github.TOKEN_URL:
            assert request.headers["Accept"] == "application/json"
            return answer({"access_token": "test-access", "token_type": "bearer"})
        if request.url.path == "/user/emails":
            return answer(emails)
        assert request.url.path == "/user"
        assert request.headers["X-GitHub-Api-Version"] == github.API_VERSION
        return answer(user or {"login": "octocat", "id": 1})

    return handle


async def test_github_uses_the_primary_verified_email_and_numeric_id() -> None:
    emails = [
        {"email": "other@example.com", "primary": False, "verified": True, "visibility": None},
        *GITHUB_EMAILS_SAMPLE,
    ]

    async with client_with(github_handler(emails)) as http:
        profile = await github.Github("github", "test-id", "test-secret").profile(
            http, "c", "v", "r"
        )

    assert profile.subject == "1"
    assert profile.email == GITHUB_SAMPLE_EMAIL
    assert profile.email_verified is True


async def test_github_without_a_primary_verified_email_is_unverified() -> None:
    emails = [{"email": "x@example.com", "primary": True, "verified": False, "visibility": None}]

    async with client_with(github_handler(emails)) as http:
        profile = await github.Github("github", "test-id", "test-secret").profile(
            http, "c", "v", "r"
        )

    assert (profile.email, profile.email_verified) == ("", False)


async def test_github_refused_exchange_is_a_platform_error_without_its_text() -> None:
    def handle(request: httpx.Request) -> httpx.Response:
        return answer({"error": "bad_verification_code", "error_description": "expired"})

    async with client_with(handle) as http:
        with pytest.raises(PlatformError) as raised:
            await github.Github("github", "test-id", "test-secret").profile(http, "c", "v", "r")
    assert (raised.value.platform, raised.value.code) == ("github", "no_token")


async def test_github_bad_user_or_email_answers_are_platform_errors() -> None:
    for handle in (
        github_handler([], {"id": "not a number"}),
        github_handler({"not": "a list"}),
    ):
        async with client_with(handle) as http:
            with pytest.raises(PlatformError):
                await github.Github("github", "test-id", "test-secret").profile(http, "c", "v", "r")


def test_configured_lists_only_the_providers_with_both_values(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    set_provider_env(monkeypatch, "GITHUB", "test-id", "test-secret")
    set_provider_env(monkeypatch, "GOOGLE", "", "test-secret")

    assert list(oauth.configured()) == ["github"]


def test_a_provider_is_offered_only_with_both_values(monkeypatch: pytest.MonkeyPatch) -> None:
    set_provider_env(monkeypatch, "GOOGLE", "test-id", "")
    set_provider_env(monkeypatch, "GITHUB", "", "test-secret")
    assert google.connect("google") is None
    assert github.connect("github") is None

    set_provider_env(monkeypatch, "GOOGLE", "test-id", "test-secret")
    set_provider_env(monkeypatch, "GITHUB", "test-id", "test-secret")
    assert isinstance(google.connect("google"), google.Google)
    assert isinstance(github.connect("github"), github.Github)


async def test_config_lists_the_offered_providers(app: FastAPI, client: AsyncClient) -> None:
    app.state.sign_in = {"google": google.Google("google", "test-id", "test-secret")}

    body = (await client.get("/api/config")).json()

    assert body["sign_in"] == [{"id": "google", "name": "Google"}]
