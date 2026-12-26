from collections.abc import Callable
from urllib.parse import parse_qs, urlsplit

import httpx
import pytest
from fastapi import FastAPI
from httpx import AsyncClient

from app import oauth
from app.platforms import PlatformError
from app.platforms.signin import github, google

# The sample address and answers come from the Google OpenID Connect and GitHub REST pages.
GOOGLE_SAMPLE_EMAIL = "jsmith@example.com"
GITHUB_SAMPLE_EMAIL = "octocat@github.com"
Handler = Callable[[httpx.Request], httpx.Response]


def client_with(handler: Handler) -> httpx.AsyncClient:
    return httpx.AsyncClient(transport=httpx.MockTransport(handler))


def answer(body: object, status: int = 200) -> httpx.Response:
    return httpx.Response(status, json=body)


def test_google_authorize_url_asks_for_openid_email_with_pkce() -> None:
    url = google.Google("test-id", "test-secret").authorize_url(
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
        profile = await google.Google("test-id", "test-secret").profile(
            http, "4/test-code", "test-verifier", "https://app.test/cb"
        )

    assert profile.subject == "10769150350006150715113"
    assert profile.email == GOOGLE_SAMPLE_EMAIL
    assert profile.email_verified is True
    token_form = dict(parse_qs(seen[0].content.decode()))
    assert token_form["code_verifier"] == ["test-verifier"]
    assert token_form["grant_type"] == ["authorization_code"]
    assert seen[1].headers["Authorization"] == "Bearer test-access"


async def test_google_email_not_verified_is_reported() -> None:
    def handle(request: httpx.Request) -> httpx.Response:
        if request.url == google.TOKEN_URL:
            return answer({"access_token": "test-access"})
        return answer({"sub": "1", "email": "Jsmith@Example.com", "email_verified": False})

    async with client_with(handle) as http:
        profile = await google.Google("test-id", "test-secret").profile(http, "c", "v", "r")

    assert (profile.email, profile.email_verified) == ("jsmith@example.com", False)


@pytest.mark.parametrize(
    ("handle", "problem"),
    [
        (lambda _: httpx.Response(400, json={"error": "invalid_grant"}), (400, None)),
        (lambda _: httpx.Response(200, text="not json"), (None, None)),
        (lambda _: answer({"token_type": "Bearer"}), (None, None)),
    ],
)
async def test_google_bad_answers_are_platform_errors(
    handle: Handler, problem: tuple[int | None, str | None]
) -> None:
    async with client_with(handle) as http:
        with pytest.raises(PlatformError) as raised:
            await google.Google("test-id", "test-secret").profile(http, "c", "v", "r")
    assert (raised.value.platform, raised.value.http_status) == ("google", problem[0])


async def test_google_userinfo_failure_is_a_platform_error() -> None:
    def handle(request: httpx.Request) -> httpx.Response:
        if request.url == google.TOKEN_URL:
            return answer({"access_token": "test-access"})
        return httpx.Response(503)

    async with client_with(handle) as http:
        with pytest.raises(PlatformError) as raised:
            await google.Google("test-id", "test-secret").profile(http, "c", "v", "r")
    assert raised.value.http_status == 503


async def test_google_network_failure_is_a_platform_error() -> None:
    def handle(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("no network", request=request)

    async with client_with(handle) as http:
        with pytest.raises(PlatformError) as raised:
            await google.Google("test-id", "test-secret").profile(http, "c", "v", "r")
    assert raised.value.platform == "google"


def test_github_authorize_url_asks_for_user_email_with_pkce() -> None:
    url = github.Github("test-id", "test-secret").authorize_url(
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
        return answer(user or {"id": 1})

    return handle


async def test_github_uses_the_primary_verified_email_and_numeric_id() -> None:
    emails = [
        {"email": "other@example.com", "primary": False, "verified": True, "visibility": None},
        {
            "email": GITHUB_SAMPLE_EMAIL,
            "primary": True,
            "verified": True,
            "visibility": "private",
        },
    ]

    async with client_with(github_handler(emails, {"id": 583231, "login": "octocat"})) as http:
        profile = await github.Github("test-id", "test-secret").profile(http, "c", "v", "r")

    assert profile.subject == "583231"
    assert profile.email == GITHUB_SAMPLE_EMAIL
    assert profile.email_verified is True


async def test_github_without_a_primary_verified_email_is_unverified() -> None:
    emails = [{"email": "x@example.com", "primary": True, "verified": False, "visibility": None}]

    async with client_with(github_handler(emails)) as http:
        profile = await github.Github("test-id", "test-secret").profile(http, "c", "v", "r")

    assert (profile.email, profile.email_verified) == ("", False)


async def test_github_error_inside_a_200_answer_is_a_platform_error() -> None:
    def handle(request: httpx.Request) -> httpx.Response:
        return answer({"error": "bad_verification_code", "error_description": "expired"})

    async with client_with(handle) as http:
        with pytest.raises(PlatformError) as raised:
            await github.Github("test-id", "test-secret").profile(http, "c", "v", "r")
    assert (raised.value.platform, raised.value.code) == ("github", "bad_verification_code")


async def test_github_token_without_error_code_is_a_platform_error() -> None:
    async with client_with(lambda _: answer({})) as http:
        with pytest.raises(PlatformError) as raised:
            await github.Github("test-id", "test-secret").profile(http, "c", "v", "r")
    assert raised.value.code == "no_token"


async def test_github_bad_user_or_email_answers_are_platform_errors() -> None:
    bad_user = github_handler([], {"id": "not a number"})
    bad_emails = github_handler({"not": "a list"})
    for handle in (bad_user, bad_emails):
        async with client_with(handle) as http:
            with pytest.raises(PlatformError):
                await github.Github("test-id", "test-secret").profile(http, "c", "v", "r")


def test_providers_are_offered_only_with_both_values(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("GOOGLE_CLIENT_ID", "test-id")
    assert google.connect() is None
    monkeypatch.setenv("GOOGLE_CLIENT_SECRET", "test-secret")
    assert isinstance(google.connect(), google.Google)
    monkeypatch.setenv("GITHUB_CLIENT_ID", "")
    monkeypatch.setenv("GITHUB_CLIENT_SECRET", "test-secret")
    assert github.connect() is None
    monkeypatch.setenv("GITHUB_CLIENT_ID", "test-id")
    assert isinstance(github.connect(), github.Github)


async def test_config_lists_the_offered_providers(app: FastAPI, client: AsyncClient) -> None:
    app.state.sign_in = {"google": google.Google("test-id", "test-secret")}

    body = (await client.get("/api/config")).json()

    assert body["sign_in"] == [{"id": "google", "name": "Google"}]


def test_configured_lists_only_the_providers_with_both_values(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("GITHUB_CLIENT_ID", "test-id")
    monkeypatch.setenv("GITHUB_CLIENT_SECRET", "test-secret")

    found = oauth.configured()

    assert list(found) == ["github"]
