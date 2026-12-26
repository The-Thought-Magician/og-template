import asyncio
import traceback
from datetime import UTC, datetime, timedelta
from urllib.parse import parse_qs

import httpx
import pytest

from app.platforms import PlatformError
from app.platforms.tokens import Tokens

NOW = datetime(2026, 1, 2, 3, 4, 5, tzinfo=UTC)


class Endpoint:
    def __init__(self, response: httpx.Response | None = None) -> None:
        self.response = response
        self.requests: list[dict[str, list[str]]] = []

    async def answer(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(parse_qs(request.content.decode()))
        # Let the other callers run while the first one is still waiting.
        await asyncio.sleep(0)
        count = len(self.requests)
        return self.response or httpx.Response(
            200, json={"access_token": f"hush-token-{count}", "expires_in": 3600}
        )

    def tokens(self) -> Tokens:
        http = httpx.AsyncClient(transport=httpx.MockTransport(self.answer))
        return Tokens(
            "Test", http, "https://login.example.com/token", lambda _now: {"secret": "hush-form"}
        )


async def test_requests_that_arrive_together_share_one_refresh() -> None:
    endpoint = Endpoint()
    tokens = endpoint.tokens()
    got = await asyncio.gather(*(tokens.get(NOW) for _ in range(5)))
    assert got == ["hush-token-1"] * 5
    assert endpoint.requests == [{"secret": ["hush-form"]}]


async def test_a_token_is_kept_until_shortly_before_it_expires() -> None:
    tokens = Endpoint().tokens()
    assert await tokens.get(NOW) == "hush-token-1"
    assert await tokens.get(NOW + timedelta(seconds=3539)) == "hush-token-1"
    assert await tokens.get(NOW + timedelta(seconds=3540)) == "hush-token-2"


@pytest.mark.parametrize(
    ("response", "status", "code"),
    [
        (httpx.Response(401, json={"error": "hush-form"}), 401, None),
        (httpx.Response(200, text="hush-token not json"), 200, "bad_token_response"),
        (httpx.Response(200, json={"access_token": "hush-token"}), 200, "bad_token_response"),
        (httpx.Response(200, json=["hush-token"]), 200, "bad_token_response"),
    ],
)
async def test_a_refusal_shows_no_secret(
    response: httpx.Response, status: int, code: str | None, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level("DEBUG")
    tokens = Endpoint(response).tokens()
    with pytest.raises(PlatformError) as caught:
        await tokens.get(NOW)
    assert (caught.value.platform, caught.value.http_status, caught.value.code) == (
        "Test",
        status,
        code,
    )
    shown = "".join(traceback.format_exception(caught.value)) + repr(caught.value) + repr(tokens)
    assert "hush" not in shown + caplog.text


async def test_nothing_shows_the_token_after_a_refresh(caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level("DEBUG")
    tokens = Endpoint().tokens()
    await tokens.get(NOW)
    assert "hush" not in repr(tokens) + str(tokens) + caplog.text
