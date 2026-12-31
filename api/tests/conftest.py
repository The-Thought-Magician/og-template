import os
from collections.abc import AsyncIterator, Awaitable, Callable
from urllib.parse import urlsplit

import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
from pydantic import SecretStr
from pydantic_settings import SettingsConfigDict
from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine

from app.config import Settings
from app.main import create_app
from app.models import Base
from app.platforms import load, payments
from app.platforms.email import Email

TEST_DATABASE_URL = os.environ["TEST_DATABASE_URL"]
# The tests drop every table, so a mistaken address must not reach real data.
if "test" not in urlsplit(TEST_DATABASE_URL).path:
    raise pytest.UsageError("The database in TEST_DATABASE_URL must have test in its name.")


class FakeMail:
    def __init__(self) -> None:
        self.sent: list[Email] = []

    async def send(self, email: Email) -> None:
        self.sent.append(email)


@pytest.fixture(scope="session")
async def tables() -> AsyncIterator[None]:
    engine = create_async_engine(TEST_DATABASE_URL)
    async with engine.begin() as connection:
        await connection.run_sync(Base.metadata.drop_all)
        await connection.run_sync(Base.metadata.create_all)
    yield
    await engine.dispose()


@pytest.fixture(autouse=True)
def no_payment_settings(monkeypatch: pytest.MonkeyPatch) -> None:
    """The developer's payment settings, in the environment or in .env, must not reach a test."""
    names = [name for name in Settings.model_fields if name.startswith(("pay", "pro_price"))]
    for platform in payments.NAMES:
        settings = load("payments", platform).Settings
        # Each class has its own copy of the config, so the base class's would not be enough.
        monkeypatch.setitem(settings.model_config, "env_file", None)
        names += settings.model_fields
    for name in names:
        monkeypatch.delenv(name.upper(), raising=False)


@pytest.fixture(autouse=True)
def no_storage_platform(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in ("STORAGE_PROVIDER", "QUEUE_PROVIDER", "SCHEDULE_PROVIDER"):
        monkeypatch.delenv(name, raising=False)


@pytest.fixture(autouse=True)
def no_realtime_platform(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("REALTIME_PROVIDER", raising=False)


@pytest.fixture(autouse=True)
def no_devops_platform(monkeypatch: pytest.MonkeyPatch) -> None:
    features = (
        "ALERTS",
        "LOGS",
        "DNS",
        "SECRETS",
        "DEPLOYS",
        "PIPELINES",
        "METRICS",
        "UPTIME",
        "CDN",
        "REGISTRIES",
        "REPOSITORIES",
    )
    for name in (f"{feature}_PROVIDER" for feature in features):
        monkeypatch.delenv(name, raising=False)


@pytest.fixture(autouse=True)
def no_browser_platforms(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in list(os.environ):
        if name.startswith("PUBLIC_"):
            monkeypatch.delenv(name)
    for name in ("ANALYTICS", "BROWSER_ERRORS", "CHAT_WIDGET", "CAPTCHA"):
        monkeypatch.delenv(f"{name}_PROVIDER", raising=False)


class IsolatedSettings(Settings):
    """Settings from the process environment only: a developer's .env file cannot reach a test."""

    model_config = SettingsConfigDict(env_file=None, extra="ignore", env_ignore_empty=True)


@pytest.fixture
def settings() -> Settings:
    return IsolatedSettings(database_url=TEST_DATABASE_URL, form_key=SecretStr("a test form key"))


@pytest.fixture
async def app(tables: None, settings: Settings) -> AsyncIterator[FastAPI]:
    app = create_app(settings)
    app.state.email = FakeMail()
    app.state.sign_in = {}
    async with app.router.lifespan_context(app):
        async with app.state.sessions.begin() as session:
            names = ", ".join(table.name for table in Base.metadata.sorted_tables)
            await session.execute(text(f"TRUNCATE {names} CASCADE"))
        yield app


@pytest.fixture
async def client(app: FastAPI) -> AsyncIterator[AsyncClient]:
    async with AsyncClient(
        transport=ASGITransport(app),
        base_url="http://test",
        headers={"Origin": "http://localhost:3000"},
    ) as client:
        yield client


@pytest.fixture
async def join(app: FastAPI) -> AsyncIterator[Callable[[str], Awaitable[AsyncClient]]]:
    """A signed up person with their own cookies. The email is <name>@example.com."""
    clients: list[AsyncClient] = []

    async def sign_up(name: str) -> AsyncClient:
        client = AsyncClient(transport=ASGITransport(app), base_url="http://test")
        clients.append(client)
        response = await client.post(
            "/api/auth/signup", json={"email": f"{name}@example.com", "password": "a long password"}
        )
        assert response.status_code == 201
        return client

    yield sign_up
    for client in clients:
        await client.aclose()
