import os
from datetime import UTC, datetime
from uuid import UUID

import pytest
from fastapi import FastAPI
from httpx import AsyncClient

from app.auth import digest
from app.config import Settings
from app.models import LoginSession, User

OWNER = "owner@example.com"


@pytest.fixture
def settings() -> Settings:
    return Settings(
        _env_file=None,  # pyright: ignore[reportCallIssue]
        database_url=os.environ["TEST_DATABASE_URL"],
        assistant_enabled=True,
        assistant_owner_email=OWNER,
        anthropic_api_key="test-key",
        email_provider="outbox",
        email_from="me@example.com",
    )


async def add_user(app: FastAPI, email: str, confirmed: bool = True) -> UUID:
    async with app.state.sessions.begin() as session:
        user = User(email=email, email_confirmed_at=datetime.now(UTC) if confirmed else None)
        session.add(user)
        await session.flush()
        session.add(
            LoginSession(
                token_hash=digest(email),
                user_id=user.id,
                expires_at=datetime(2100, 1, 1, tzinfo=UTC),
            )
        )
        return user.id


def sign_in(client: AsyncClient, email: str) -> None:
    client.cookies.set("session", email)


@pytest.fixture
async def owner(app: FastAPI) -> UUID:
    return await add_user(app, OWNER)
