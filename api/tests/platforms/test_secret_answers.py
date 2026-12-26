"""Secrets platforms follow every page, and an answer of another shape is an error."""

import httpx
import pytest
from samples import load_sample, platform, use_settings
from test_secret_platforms import google_account

from app.platforms import PlatformError
from app.platforms.secrets import Secrets

__all__ = ["google_account"]


def connect(
    name: str, monkeypatch: pytest.MonkeyPatch, *bodies: object
) -> tuple[Secrets, list[httpx.Request]]:
    use_settings(monkeypatch, load_sample("secrets", name))
    waiting = list(bodies)
    asked: list[httpx.Request] = []

    def answer(request: httpx.Request) -> httpx.Response:
        if "oauth2" in str(request.url):
            return httpx.Response(200, json={"access_token": "test-access", "expires_in": 3600})
        asked.append(request)
        return httpx.Response(200, json=waiting.pop(0))

    http = httpx.AsyncClient(transport=httpx.MockTransport(answer))
    return platform("secrets", name).connect(http), asked


@pytest.mark.parametrize(
    ("name", "first", "second", "carried"),
    [
        (
            "aws_secrets",
            {"SecretList": [{"Name": "a"}], "NextToken": "t"},
            {"SecretList": [{"Name": "b"}]},
            "NextToken",
        ),
        (
            "google_secrets",
            {"secrets": [{"name": "projects/1/secrets/a"}], "nextPageToken": "t"},
            {"secrets": [{"name": "projects/1/secrets/b"}]},
            "pageToken=t",
        ),
        (
            "azure_key_vault",
            {
                "value": [{"id": "https://myvault.vault.azure.net/secrets/a"}],
                "nextLink": "https://myvault.vault.azure.net:443/secrets?$skiptoken=t",
            },
            {"value": [{"id": "https://myvault.vault.azure.net/secrets/b"}]},
            "skiptoken=t",
        ),
    ],
)
async def test_names_follow_every_page(
    name: str, first: object, second: object, carried: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    secrets, asked = connect(name, monkeypatch, first, second)
    assert await secrets.names() == ["a", "b"]
    assert carried in str(asked[1].url) + asked[1].content.decode()


@pytest.mark.parametrize(
    "link",
    ["https://evil.example/secrets", "http://myvault.vault.azure.net/secrets", "https://["],
)
async def test_azure_does_not_send_the_token_elsewhere(
    link: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    secrets, asked = connect("azure_key_vault", monkeypatch, {"value": [], "nextLink": link})
    with pytest.raises(PlatformError):
        await secrets.names()
    assert len(asked) == 1


@pytest.mark.parametrize(
    ("name", "operation", "body", "code"),
    [
        ("aws_secrets", "names", {}, "unexpected_answer"),
        ("google_secrets", "names", [], "unexpected_answer"),
        ("google_secrets", "read", {"payload": {"data": "%%"}}, "not_text"),
        ("doppler", "read", {"value": {"computed": None}}, "unexpected_answer"),
        ("doppler", "names", {"names": None}, "unexpected_answer"),
        ("infisical", "read", {"secret": "x"}, "unexpected_answer"),
        (
            "infisical",
            "read",
            {"secret": {"secretValue": "x", "secretValueHidden": True}},
            "hidden",
        ),
        ("infisical", "names", {"secrets": None}, "unexpected_answer"),
        ("infisical", "names", {"secrets": [{}]}, "unexpected_answer"),
        ("vault", "names", {"data": {"keys": None}}, "unexpected_answer"),
        ("vault", "read", {"data": {"data": None}}, "no_such_field"),
    ],
)
async def test_an_odd_answer_is_an_error(
    name: str, operation: str, body: object, code: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    secrets, _ = connect(name, monkeypatch, body)
    with pytest.raises(PlatformError, match=code):
        await (secrets.read("x") if operation == "read" else secrets.names())
