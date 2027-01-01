"""Each person's own AI limits: the routes, and what they show about today."""

from collections.abc import Awaitable, Callable
from datetime import UTC, datetime
from decimal import Decimal

import pytest
from fastapi import FastAPI
from httpx import AsyncClient
from sqlalchemy import select

from app.ai_limits import requests_a_day
from app.config import Settings
from app.main import create_app
from app.models import AiLimits, AiPersonRequests, User

Join = Callable[[str], Awaitable[AsyncClient]]
ROUTE = "/api/account/ai-limits"


@pytest.fixture
def settings(settings: Settings) -> Settings:
    settings.ai_text_provider = "claude_cli"
    settings.claude_cli_owner_email = "owner@example.com"
    settings.assistant_daily_limit_usd = Decimal(1)
    return settings


async def test_the_status_shows_the_defaults_and_nothing_used(app: FastAPI, join: Join) -> None:
    client = await join("owner")
    response = await client.get(ROUTE)
    assert response.status_code == 200
    assert response.json() == {
        "requests_a_day": None,
        "dollars_a_day": None,
        "requests_used_today": 0,
        "dollars_used_today": "0",
        "dollars_allowed_today": "1",
        "requests_default": 10,
        "dollars_default": "1",
    }


async def test_the_defaults_follow_the_plan_and_the_maximum(
    app: FastAPI, join: Join, settings: Settings
) -> None:
    client = await join("owner")
    settings.pro_team_ai_requests = 200
    settings.assistant_max_limit_usd = Decimal("0.5")
    shown = (await client.get(ROUTE)).json()
    assert (shown["requests_default"], shown["dollars_default"]) == (10, "0.5")
    async with app.state.sessions.begin() as session:
        user = await session.scalar(select(User).where(User.email == "owner@example.com"))
        assert user is not None
        user.plan = "pro"
    shown = (await client.get(ROUTE)).json()
    assert shown["requests_default"] == 200


async def test_a_person_sets_their_limits_and_they_are_kept(app: FastAPI, join: Join) -> None:
    client = await join("owner")
    saved = await client.post(ROUTE, json={"requests_a_day": 7, "dollars_a_day": "0.25"})
    assert saved.status_code == 200
    assert saved.json()["requests_a_day"] == 7
    assert Decimal(saved.json()["dollars_a_day"]) == Decimal("0.25")
    assert Decimal(saved.json()["dollars_allowed_today"]) == Decimal("0.25")
    async with app.state.sessions() as session:
        stored = await session.scalar(select(AiLimits))
        assert stored is not None
        assert (stored.requests_a_day, stored.dollars_a_day) == (7, 250_000_000)
        assert await requests_a_day(session, stored.user_id) == 7


async def test_a_limit_left_out_goes_back_to_its_default(app: FastAPI, join: Join) -> None:
    client = await join("owner")
    await client.post(ROUTE, json={"requests_a_day": 3})
    cleared = await client.post(ROUTE, json={})
    assert cleared.json()["requests_a_day"] is None
    assert cleared.json()["dollars_a_day"] is None


async def test_the_dollar_limit_is_never_above_the_maximum(
    app: FastAPI, join: Join, settings: Settings
) -> None:
    client = await join("owner")
    settings.assistant_max_limit_usd = Decimal("0.5")
    saved = await client.post(ROUTE, json={"dollars_a_day": "2"})
    assert Decimal(saved.json()["dollars_a_day"]) == 2
    assert Decimal(saved.json()["dollars_allowed_today"]) == Decimal("0.5")


async def test_the_status_counts_what_is_used_today(app: FastAPI, join: Join) -> None:
    client = await join("owner")
    async with app.state.sessions.begin() as session:
        user = await session.scalar(select(User).where(User.email == "owner@example.com"))
        assert user is not None
        session.add(AiPersonRequests(user_id=user.id, day=datetime.now(UTC).date(), used=4))
    body = (await client.get(ROUTE)).json()
    assert body["requests_used_today"] == 4


@pytest.mark.parametrize(
    "body",
    [
        {"requests_a_day": -1},
        {"requests_a_day": 100_001},
        {"dollars_a_day": "0.0000000001"},
        {"dollars_a_day": "1001"},
        {"unknown": 1},
    ],
)
async def test_a_bad_limit_is_refused(app: FastAPI, join: Join, body: dict[str, object]) -> None:
    client = await join("owner")
    response = await client.post(ROUTE, json=body)
    assert response.status_code == 422


async def test_a_signed_out_person_is_refused(client: AsyncClient) -> None:
    response = await client.get(ROUTE)
    assert response.status_code == 401


def test_the_routes_are_there_only_with_ai_or_the_assistant(settings: Settings) -> None:
    # Included routers are not in app.routes, so the paths are read from the OpenAPI schema.
    settings.ai_text_provider = None
    settings.assistant_enabled = False
    assert ROUTE not in create_app(settings).openapi()["paths"]
    settings.assistant_enabled = True
    settings.assistant_owner_email = "owner@example.com"
    assert ROUTE in create_app(settings).openapi()["paths"]
    settings.assistant_enabled = False
    settings.ai_text_provider = "claude_cli"
    assert ROUTE in create_app(settings).openapi()["paths"]
