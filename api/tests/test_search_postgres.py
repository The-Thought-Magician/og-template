"""Our own search, on a real Postgres."""

from collections.abc import AsyncIterator
from uuid import UUID, uuid4

import pytest
from sqlalchemy import delete
from sqlalchemy.ext.asyncio import AsyncEngine, async_sessionmaker, create_async_engine

from app.models import User
from app.platforms.search import Document
from app.platforms.search.postgres import PostgresSearch
from tests.conftest import TEST_DATABASE_URL


@pytest.fixture
async def engine(tables: None) -> AsyncIterator[AsyncEngine]:
    engine = create_async_engine(TEST_DATABASE_URL)
    yield engine
    await engine.dispose()


@pytest.fixture
def search(engine: AsyncEngine) -> PostgresSearch:
    return PostgresSearch(async_sessionmaker(engine))


async def new_owner(engine: AsyncEngine) -> UUID:
    async with async_sessionmaker(engine).begin() as session:
        user = User(email=f"{uuid4()}@example.com")
        session.add(user)
        await session.flush()
        return user.id


async def test_finds_by_word_and_its_forms_best_first(
    engine: AsyncEngine, search: PostgresSearch
) -> None:
    owner = await new_owner(engine)
    weak = Document("a", "Shopping", "one invoice")
    strong = Document("b", "Invoices", "invoices and more invoices")
    other = Document("c", "Holiday", "beach")
    for document in (weak, strong, other):
        await search.add(owner, document)
    assert await search.find(owner, "invoice", 10) == [strong, weak]
    assert await search.find(owner, "invoice", 1) == [strong]
    assert await search.find(owner, "nothing", 10) == []
    assert await search.find(owner, "", 10) == []


async def test_adding_an_id_again_replaces_it_and_remove_takes_it_away(
    engine: AsyncEngine, search: PostgresSearch
) -> None:
    owner = await new_owner(engine)
    await search.add(owner, Document("a", "Old", "apples"))
    await search.add(owner, Document("a", "New", "pears"))
    assert await search.find(owner, "apples", 10) == []
    assert await search.find(owner, "pears", 10) == [Document("a", "New", "pears")]
    await search.remove(owner, "a")
    await search.remove(owner, "a")
    assert await search.find(owner, "pears", 10) == []


async def test_one_owner_never_reaches_another_owners_documents(
    engine: AsyncEngine, search: PostgresSearch
) -> None:
    mine, theirs = await new_owner(engine), await new_owner(engine)
    secret = Document("a", "Secret", "apples")
    await search.add(theirs, secret)
    hostile = f"apples' OR '1'='1 -secret or {theirs} | !x & *:*"
    for query in ("apples", "apples or secret", "-nothing", hostile):
        assert await search.find(mine, query, 10) == []
    # The same id is a document of its own for each owner.
    await search.add(mine, Document("a", "Mine", "apples"))
    await search.remove(mine, "a")
    assert await search.find(theirs, "apples", 10) == [secret]


async def test_removing_the_account_removes_its_documents(
    engine: AsyncEngine, search: PostgresSearch
) -> None:
    owner = await new_owner(engine)
    await search.add(owner, Document("a", "Title", "apples"))
    async with async_sessionmaker(engine).begin() as session:
        await session.execute(delete(User).where(User.id == owner))
    assert await search.find(owner, "apples", 10) == []
