"""Our own nearest vectors: exact cosine search in the app's database.

It needs no extension, and it reads all of an owner's vectors for each question.

https://www.postgresql.org/docs/current/functions-array.html
"""

from collections.abc import Sequence
from dataclasses import dataclass
from uuid import UUID

from sqlalchemy import delete, text
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.models import SearchVector

# The cosine of the angle between the two. A vector of zeros has no direction, so it comes last.
NEAREST = text("""
    SELECT v.id FROM search_vectors AS v
    WHERE v.owner_id = :owner AND cardinality(v.vector) = :size
    ORDER BY (
        SELECT sum(a * b) / nullif(sqrt(sum(a * a)) * sqrt(sum(b * b)), 0)
        FROM unnest(v.vector, CAST(:vector AS double precision[])) AS pair(a, b)
    ) DESC NULLS LAST, v.id
    LIMIT :limit
""")


@dataclass(frozen=True)
class PostgresVectors:
    sessions: async_sessionmaker[AsyncSession]

    async def add(self, owner: UUID, id: str, vector: Sequence[float]) -> None:
        row = insert(SearchVector).values(owner_id=owner, id=id, vector=list(vector))
        replaced = row.on_conflict_do_update(
            index_elements=[SearchVector.owner_id, SearchVector.id],
            set_={"vector": row.excluded.vector},
        )
        async with self.sessions.begin() as session:
            await session.execute(replaced)

    async def remove(self, owner: UUID, id: str) -> None:
        theirs = delete(SearchVector).where(SearchVector.owner_id == owner, SearchVector.id == id)
        async with self.sessions.begin() as session:
            await session.execute(theirs)

    async def nearest(self, owner: UUID, vector: Sequence[float], limit: int) -> list[str]:
        values = {"owner": owner, "vector": list(vector), "size": len(vector), "limit": limit}
        async with self.sessions() as session:
            return list(await session.scalars(NEAREST, values))
