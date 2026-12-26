import pytest
from fastapi import FastAPI
from httpx import AsyncClient
from sqlalchemy import text

from app.config import Settings
from app.db import Session
from app.main import create_app


async def test_health(client: AsyncClient) -> None:
    assert (await client.get("/api/health")).json() == {"status": "ok"}


async def test_config_without_keys(client: AsyncClient) -> None:
    assert (await client.get("/api/config")).json() == {
        "app_name": "OG Template",
        "insights": True,
        "payments": False,
        "free_daily_limit": 5,
        "pro_daily_limit": 100,
    }


def test_payments_need_all_three_values(settings: Settings) -> None:
    settings.stripe_secret_key = "sk_test"
    settings.stripe_webhook_secret = "whsec"
    assert not settings.payments_ready
    settings.stripe_price_id = "price_1"
    assert settings.payments_ready


async def test_invalid_input_and_database_session(app: FastAPI, client: AsyncClient) -> None:
    @app.get("/probe")
    async def probe(number: int, session: Session) -> int | None:
        return await session.scalar(text("select cast(:n as int) + 1"), {"n": number})

    assert (await client.get("/probe?number=1")).json() == 2
    response = await client.get("/probe?number=x")
    assert response.status_code == 422
    assert response.json()["detail"].startswith("number: ")


def test_settings_come_from_the_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("DATABASE_URL", "postgresql+psycopg://x@127.0.0.1/x")
    monkeypatch.setenv("APP_NAME", "Rain Check")
    assert create_app().title == "Rain Check"
