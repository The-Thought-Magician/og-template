import asyncio
import os
from collections.abc import AsyncIterator

import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine, create_async_engine

TEST_DATABASE_URL = os.environ["TEST_DATABASE_URL"]
SCHEMA = "migration_test"
BEFORE = "c41e9a7d2b60"
URL = f"{TEST_DATABASE_URL}?options=-csearch_path%3D{SCHEMA}"


@pytest.fixture
async def engine() -> AsyncIterator[AsyncEngine]:
    """An empty schema of its own, so that the other tests' tables are left alone."""
    admin = create_async_engine(TEST_DATABASE_URL)
    async with admin.begin() as connection:
        await connection.execute(text(f"DROP SCHEMA IF EXISTS {SCHEMA} CASCADE"))
        await connection.execute(text(f"CREATE SCHEMA {SCHEMA}"))
    engine = create_async_engine(URL)
    yield engine
    await engine.dispose()
    async with admin.begin() as connection:
        await connection.execute(text(f"DROP SCHEMA {SCHEMA} CASCADE"))
    await admin.dispose()


async def migrate(step: str, revision: str) -> None:
    # env.py starts its own event loop, so it needs a thread without one.
    run = command.upgrade if step == "up" else command.downgrade
    await asyncio.to_thread(run, Config("alembic.ini"), revision)


async def rows(engine: AsyncEngine, query: str) -> list[tuple[object, ...]]:
    async with engine.connect() as connection:
        return [tuple(row) for row in await connection.execute(text(query))]


async def test_the_razorpay_subscription_moves_to_its_table_and_back(
    engine: AsyncEngine, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("DATABASE_URL", URL)
    await migrate("up", BEFORE)
    async with engine.begin() as connection:
        await connection.execute(
            text(
                "INSERT INTO users (id, email, plan, razorpay_subscription_id) VALUES "
                "(gen_random_uuid(), 'pro@example.com', 'pro', 'sub_pro'), "
                "(gen_random_uuid(), 'free@example.com', 'free', 'sub_free'), "
                "(gen_random_uuid(), 'new@example.com', 'free', NULL)"
            )
        )

    await migrate("up", "head")

    moved = (
        "SELECT email, provider, external_id, status FROM subscriptions "
        "JOIN users ON users.id = user_id ORDER BY email"
    )
    assert await rows(engine, moved) == [
        ("free@example.com", "razorpay", "sub_free", "open"),
        ("pro@example.com", "razorpay", "sub_pro", "active"),
    ]

    # A later, ended subscription must not replace the live one on the way back.
    async with engine.begin() as connection:
        await connection.execute(
            text(
                "INSERT INTO subscriptions "
                "(id, user_id, provider, external_id, status, created_at) "
                "SELECT gen_random_uuid(), id, 'razorpay', 'sub_old', 'ended', "
                "now() + interval '1 day' FROM users WHERE email = 'pro@example.com'"
            )
        )
    await migrate("down", BEFORE)

    back = "SELECT email, razorpay_subscription_id FROM users ORDER BY email"
    assert await rows(engine, back) == [
        ("free@example.com", "sub_free"),
        ("new@example.com", None),
        ("pro@example.com", "sub_pro"),
    ]
