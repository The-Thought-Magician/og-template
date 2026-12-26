"""Our own search: Postgres full text search, on the app's database.

https://www.postgresql.org/docs/current/textsearch-controls.html
"""

from dataclasses import dataclass
from uuid import UUID

from sqlalchemy import delete, func, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.models import SearchDocument
from app.platforms.search import Document

# The stored words are made with the same language, in app/models.py.
LANGUAGE = "english"


@dataclass(frozen=True)
class PostgresSearch:
    sessions: async_sessionmaker[AsyncSession]

    async def add(self, owner: UUID, document: Document) -> None:
        row = insert(SearchDocument).values(
            owner_id=owner, id=document.id, title=document.title, text=document.text
        )
        replaced = row.on_conflict_do_update(
            index_elements=[SearchDocument.owner_id, SearchDocument.id],
            set_={"title": row.excluded.title, "text": row.excluded.text},
        )
        async with self.sessions.begin() as session:
            await session.execute(replaced)

    async def remove(self, owner: UUID, id: str) -> None:
        theirs = delete(SearchDocument).where(
            SearchDocument.owner_id == owner, SearchDocument.id == id
        )
        async with self.sessions.begin() as session:
            await session.execute(theirs)

    async def find(self, owner: UUID, query: str, limit: int) -> list[Document]:
        # websearch_to_tsquery takes any text a person types and never fails on it.
        words = func.websearch_to_tsquery(LANGUAGE, query)
        matching = (
            select(SearchDocument.id, SearchDocument.title, SearchDocument.text)
            .where(SearchDocument.owner_id == owner, SearchDocument.words.bool_op("@@")(words))
            .order_by(func.ts_rank(SearchDocument.words, words).desc(), SearchDocument.id)
            .limit(limit)
        )
        async with self.sessions() as session:
            rows = await session.execute(matching)
            return [Document(row.id, row.title, row.text) for row in rows]
