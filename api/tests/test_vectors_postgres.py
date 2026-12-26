"""Our own nearest vectors, on a real Postgres."""

from collections.abc import AsyncIterator
from uuid import UUID, uuid4

import pytest
from sqlalchemy import delete
from sqlalchemy.ext.asyncio import AsyncEngine, async_sessionmaker, create_async_engine

from app.models import User
from app.platforms.vectors.postgres import PostgresVectors
from tests.conftest import TEST_DATABASE_URL


@pytest.fixture
async def engine(tables: None) -> AsyncIterator[AsyncEngine]:
    engine = create_async_engine(TEST_DATABASE_URL)
    yield engine
    await engine.dispose()


@pytest.fixture
def vectors(engine: AsyncEngine) -> PostgresVectors:
    return PostgresVectors(async_sessionmaker(engine))


async def new_owner(engine: AsyncEngine) -> UUID:
    async with async_sessionmaker(engine).begin() as session:
        user = User(email=f"{uuid4()}@example.com")
        session.add(user)
        await session.flush()
        return user.id


async def test_nearest_by_direction_first(engine: AsyncEngine, vectors: PostgresVectors) -> None:
    owner = await new_owner(engine)
    await vectors.add(owner, "far", [0.0, 1.0])
    await vectors.add(owner, "near", [5.0, 0.5])
    await vectors.add(owner, "same", [2.0, 0.0])
    await vectors.add(owner, "zero", [0.0, 0.0])
    await vectors.add(owner, "longer", [1.0, 0.0, 0.0])
    # A vector of another length is left out, and one with no direction comes last.
    assert await vectors.nearest(owner, [1.0, 0.0], 10) == ["same", "near", "far", "zero"]
    assert await vectors.nearest(owner, [1.0, 0.0], 1) == ["same"]


async def test_adding_an_id_again_replaces_it_and_remove_takes_it_away(
    engine: AsyncEngine, vectors: PostgresVectors
) -> None:
    owner = await new_owner(engine)
    await vectors.add(owner, "a", [1.0, 0.0])
    await vectors.add(owner, "b", [1.0, 1.0])
    await vectors.add(owner, "a", [0.0, 1.0])
    assert await vectors.nearest(owner, [1.0, 0.0], 10) == ["b", "a"]
    await vectors.remove(owner, "b")
    await vectors.remove(owner, "b")
    assert await vectors.nearest(owner, [1.0, 0.0], 10) == ["a"]


async def test_one_owner_never_reaches_another_owners_vectors(
    engine: AsyncEngine, vectors: PostgresVectors
) -> None:
    mine, theirs = await new_owner(engine), await new_owner(engine)
    await vectors.add(theirs, "a", [1.0, 0.0])
    assert await vectors.nearest(mine, [1.0, 0.0], 10) == []
    # The same id is a vector of its own for each owner.
    await vectors.add(mine, "a", [1.0, 0.0])
    await vectors.remove(mine, "a")
    assert await vectors.nearest(theirs, [1.0, 0.0], 10) == ["a"]


async def test_removing_the_account_removes_its_vectors(
    engine: AsyncEngine, vectors: PostgresVectors
) -> None:
    owner = await new_owner(engine)
    await vectors.add(owner, "a", [1.0])
    async with async_sessionmaker(engine).begin() as session:
        await session.execute(delete(User).where(User.id == owner))
    assert await vectors.nearest(owner, [1.0], 10) == []
