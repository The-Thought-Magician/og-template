"""Nearest vectors among one owner's. A platform has PLATFORM and `connect(http) -> Vectors`.

One owner can never read, replace or remove another's vector: a platform knows each vector by
`key`, which is made from the owner and the id, and every query carries the owner as a filter
or namespace of its own. Give a collection the cosine measure. postgres.py is our own.
"""

from collections.abc import Sequence
from typing import Protocol
from uuid import UUID, uuid5

import httpx
from pydantic import BaseModel, ValidationError

from app.platforms import PlatformError


class Vectors(Protocol):
    """Each method raises PlatformError. A platform may take a moment to show a change."""

    async def add(self, owner: UUID, id: str, vector: Sequence[float]) -> None:
        """Add the vector, or replace the owner's vector of the same id."""
        ...

    async def remove(self, owner: UUID, id: str) -> None:
        """Removing what is not there is not an error."""
        ...

    async def nearest(self, owner: UUID, vector: Sequence[float], limit: int) -> list[str]:
        """The ids of the owner's vectors, nearest first."""
        ...


def key(owner: UUID, id: str) -> UUID:
    """What a platform knows the vector by: a UUID, as some of them ask, with nothing private."""
    return uuid5(owner, id)


class Stored(BaseModel):
    owner: str
    vector_id: str


def record(owner: UUID, id: str) -> dict[str, str]:
    return {"owner": str(owner), "vector_id": id}


def ids(platform: str, response: httpx.Response, owner: UUID, rows: object) -> list[str]:
    if not isinstance(rows, list):
        raise PlatformError(platform, response.status_code, "unexpected_answer")
    try:
        stored = [Stored.model_validate(row) for row in rows]
    except ValidationError:
        raise PlatformError(platform, response.status_code, "unexpected_answer") from None
    # The request already keeps to the owner. A wrongly set up index must not undo that.
    return [s.vector_id for s in stored if s.owner == str(owner)]


def field(rows: object, name: str) -> object:
    """One field of each match. Anything else is left as it is, for `ids` to refuse."""
    if not isinstance(rows, list):
        return rows
    return [row.get(name) if isinstance(row, dict) else row for row in rows]
