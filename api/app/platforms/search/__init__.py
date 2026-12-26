"""Search in one owner's documents. A platform file has PLATFORM and `connect(http) -> Search`.

One owner can never read, replace or remove another's document: a platform knows each document
by `key`, which is made from the owner and the id, and every search carries the owner as a
filter of its own, beside the query text. postgres.py is our own.
"""

from dataclasses import dataclass
from typing import Protocol
from uuid import UUID, uuid5

import httpx
from pydantic import BaseModel, ValidationError

from app.platforms import PlatformError


@dataclass(frozen=True)
class Document:
    id: str
    title: str
    text: str


class Search(Protocol):
    """Each method raises PlatformError. A platform may take a moment to show a change."""

    async def add(self, owner: UUID, document: Document) -> None:
        """Add the document, or replace the owner's document of the same id."""
        ...

    async def remove(self, owner: UUID, id: str) -> None:
        """Removing what is not there is not an error."""
        ...

    async def find(self, owner: UUID, query: str, limit: int) -> list[Document]:
        """The owner's documents that match, best first."""
        ...


def key(owner: UUID, id: str) -> str:
    """The id that a platform knows the document by: letters and digits, and nothing private."""
    return uuid5(owner, id).hex


class Stored(BaseModel):
    owner: str
    document_id: str
    title: str
    text: str


def record(owner: UUID, document: Document) -> dict[str, str]:
    return {
        "owner": str(owner),
        "document_id": document.id,
        "title": document.title,
        "text": document.text,
    }


def documents(platform: str, response: httpx.Response, owner: UUID, rows: object) -> list[Document]:
    if not isinstance(rows, list):
        raise PlatformError(platform, response.status_code, "unexpected_answer")
    try:
        stored = [Stored.model_validate(row) for row in rows]
    except ValidationError:
        # The error would hold the documents, so it is not passed on.
        raise PlatformError(platform, response.status_code, "unexpected_answer") from None
    # The filter in the request already does this. A wrongly set up index must not undo it.
    return [Document(s.document_id, s.title, s.text) for s in stored if s.owner == str(owner)]
