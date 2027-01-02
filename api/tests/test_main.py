import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
from sqlalchemy import text

from app.config import AppSettings, Settings
from app.db import Session
from app.main import create_app


async def test_health(client: AsyncClient) -> None:
    assert (await client.get("/api/health")).json() == {"status": "ok"}


async def test_config_without_keys(client: AsyncClient) -> None:
    assert (await client.get("/api/config")).json() == {
        "app_name": "OG Template",
        "insights": True,
        "ai": False,
        "boards": False,
        "teams": False,
        "tables": False,
        "forms_app": False,
        "crm": False,
        "meetings": False,
        "talk": False,
        "automations": False,
        "automation_email": False,
        "email": True,
        "money": False,
        "files": False,
        "payments": False,
        "invoices": False,
        "portal": False,
        "store": False,
        "free_daily_limit": 5,
        "pro_daily_limit": 100,
        "pro_price": None,
        "sign_in": [],
        "realtime": False,
        "platforms": {},
        "settings": {},
        "connect_sites": [],
    }


async def test_config_shows_whether_automation_email_is_on(
    settings: Settings, client: AsyncClient
) -> None:
    settings.automation_email = True
    assert (await client.get("/api/config")).json()["automation_email"] is True


async def test_config_shows_whether_an_email_provider_is_set(
    app: FastAPI, client: AsyncClient
) -> None:
    app.state.email = object()
    assert (await client.get("/api/config")).json()["email"] is True
    app.state.email = None
    assert (await client.get("/api/config")).json()["email"] is False


async def test_config_shows_pro_price(settings: Settings, client: AsyncClient) -> None:
    settings.pro_price = "₹299 a month"
    assert (await client.get("/api/config")).json()["pro_price"] == "₹299 a month"


def test_default_ai_model_is_haiku() -> None:
    assert Settings.model_fields["ai_model"].default == "claude-haiku-5-5"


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


@pytest.mark.parametrize(
    ("method", "origin", "status"),
    [
        ("POST", "http://evil.example", 403),
        ("POST", "null", 403),
        ("POST", "http://localhost:3000", 200),
        ("POST", None, 200),
        ("GET", "http://evil.example", 200),
    ],
)
async def test_post_from_another_origin_is_refused(
    app: FastAPI, client: AsyncClient, method: str, origin: str | None, status: int
) -> None:
    @app.api_route("/probe", methods=["GET", "POST"])
    async def probe(settings: AppSettings) -> str:
        return settings.app_name

    del client.headers["Origin"]
    headers = {} if origin is None else {"Origin": origin}
    response = await client.request(method, "/probe", headers=headers)

    assert response.status_code == status
    if status == 403:
        assert response.json() == {"detail": "This request came from another site."}


async def test_origin_check_covers_included_routers(client: AsyncClient) -> None:
    response = await client.post("/api/auth/logout", headers={"Origin": "http://evil.example"})
    assert response.status_code == 403
    assert response.json() == {"detail": "This request came from another site."}


async def test_unexpected_error_is_one_plain_sentence(app: FastAPI) -> None:
    @app.get("/broken")
    async def broken() -> None:
        raise RuntimeError("secret detail")

    transport = ASGITransport(app, raise_app_exceptions=False)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        response = await client.get("/broken")
    assert response.status_code == 500
    assert response.json() == {"detail": "Something went wrong. Try again."}
