import os
from uuid import UUID

import pytest
from fastapi import FastAPI
from world import OWNER, Outside, add_user, new_conversation

from app.assistant.gate import Gate
from app.assistant.toolbox import toolbox
from app.config import Settings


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


@pytest.fixture
async def owner(app: FastAPI) -> UUID:
    return await add_user(app, OWNER)


@pytest.fixture
def outside(app: FastAPI) -> Outside:
    app.state.email = Outside()
    return app.state.email


@pytest.fixture
def gate(app: FastAPI, settings: Settings, outside: Outside) -> Gate:
    return Gate(app.state.sessions, settings, toolbox(), outside)


@pytest.fixture
async def chat(app: FastAPI, owner: UUID) -> UUID:
    return await new_conversation(app, owner)
