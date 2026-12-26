import os
from collections.abc import AsyncIterator

import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine

from app.config import Settings
from app.main import create_app
from app.models import Base
from app.platforms import PlatformSettings
from app.platforms.email import Email

TEST_DATABASE_URL = os.environ["TEST_DATABASE_URL"]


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
    """The payment platforms read their own settings, so the developer's must not reach them."""
    monkeypatch.setitem(PlatformSettings.model_config, "env_file", None)
    for name in [*os.environ]:
        if name.startswith(("RAZORPAY_", "STRIPE_")):
            monkeypatch.delenv(name)


@pytest.fixture
def settings() -> Settings:
    return Settings(_env_file=None, database_url=TEST_DATABASE_URL)  # pyright: ignore[reportCallIssue]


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
