"""Sign up with a captcha. A refusal comes before the database, so most tests need none."""

from typing import Any

import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient

from app.config import Settings
from app.main import create_app
from app.platforms import PlatformError
from app.platforms.captcha.turnstile import Turnstile

FORM = {"email": "ada@example.com", "password": "secret-password"}


class Checker:
    def __init__(self, answer: bool | PlatformError) -> None:
        self.answer = answer
        self.seen: list[str] = []

    async def passed(self, token: str) -> bool:
        self.seen.append(token)
        if isinstance(self.answer, PlatformError):
            raise self.answer
        return self.answer


async def sign_up(app: FastAPI, **more: str) -> tuple[int, Any]:
    async with AsyncClient(transport=ASGITransport(app), base_url="http://test") as client:
        response = await client.post("/api/auth/signup", json={**FORM, **more})
    return response.status_code, response.json()


@pytest.mark.parametrize(
    ("answer", "token", "status", "detail"),
    [
        (True, None, 400, "Complete the captcha and try again."),
        (False, "visitor-token", 400, "The captcha was not accepted. Try again."),
        (
            PlatformError("Turnstile", 500),
            "visitor-token",
            503,
            "The captcha check is unavailable. Try again later.",
        ),
    ],
)
async def test_sign_up_is_refused_without_a_passed_captcha(
    answer: bool | PlatformError,
    token: str | None,
    status: int,
    detail: str,
    settings: Settings,
) -> None:
    app = create_app(settings)
    checker = Checker(answer)
    app.state.captcha = checker
    more = {} if token is None else {"captcha": token}
    assert await sign_up(app, **more) == (status, {"detail": detail})
    assert checker.seen == ([] if token is None else [token])


async def test_a_passed_captcha_creates_the_account(app: FastAPI) -> None:
    checker = Checker(True)
    app.state.captcha = checker
    status, _ = await sign_up(app, captcha="visitor-token")
    assert status == 201
    assert checker.seen == ["visitor-token"]


def test_no_provider_means_no_captcha(settings: Settings) -> None:
    assert create_app(settings).state.captcha is None


def test_the_chosen_captcha_is_connected(
    settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("TURNSTILE_SECRET_KEY", "test-secret")
    chosen = settings.model_copy(update={"captcha_provider": "turnstile"})
    assert isinstance(create_app(chosen).state.captcha, Turnstile)
