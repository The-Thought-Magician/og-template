"""Typesense. The collection's schema needs `owner`, `document_id`, `title` and `text` strings.

https://typesense.org/docs/28.0/api/documents.html
https://typesense.org/docs/28.0/api/federated-multi-search.html
https://github.com/typesense/typesense-api-spec (the shape of the answer)"""

from dataclasses import dataclass
from uuid import UUID

import httpx
from pydantic import SecretStr, field_validator

from app.platforms import (
    Platform,
    PlatformError,
    PlatformSettings,
    call,
    read_answer,
    secure_address,
    short_code,
)
from app.platforms.search import Document, Search, documents, key, record

PLATFORM = Platform(
    name="Typesense",
    kind="backend",
    docs="https://typesense.org/docs/28.0/api/documents.html",
    tested="fake",
)


class Settings(PlatformSettings):
    typesense_url: str
    typesense_api_key: SecretStr
    typesense_collection: str

    @field_validator("typesense_url")
    @classmethod
    def secure(cls, value: str) -> str:
        return secure_address(value)


@dataclass(frozen=True)
class Typesense:
    http: httpx.AsyncClient
    settings: Settings

    async def _call(self, method: str, url: str, values: object = None) -> httpx.Response:
        request = self.http.build_request(
            method,
            url,
            json=values,
            headers={"X-TYPESENSE-API-KEY": self.settings.typesense_api_key.get_secret_value()},
        )
        return await call(PLATFORM.name, self.http, request)

    def _documents(self) -> str:
        collection = self.settings.typesense_collection
        return f"{self.settings.typesense_url}/collections/{collection}/documents"

    async def add(self, owner: UUID, document: Document) -> None:
        row = {"id": key(owner, document.id)} | record(owner, document)
        response = await self._call("POST", f"{self._documents()}?action=upsert", row)
        read_answer(PLATFORM.name, response, "id")

    async def remove(self, owner: UUID, id: str) -> None:
        url = f"{self._documents()}/{key(owner, id)}?ignore_not_found=true"
        await self._call("DELETE", url)

    async def find(self, owner: UUID, query: str, limit: int) -> list[Document]:
        # A search by multi_search is a POST, so the words are not in the address.
        search = {
            "collection": self.settings.typesense_collection,
            "q": query,
            "query_by": "title,text",
            "filter_by": f"owner:={owner}",
            "per_page": limit,
        }
        url = f"{self.settings.typesense_url}/multi_search"
        response = await self._call("POST", url, {"searches": [search]})
        code = short_code(response, ("results", "0", "code"))
        if code:
            raise PlatformError(PLATFORM.name, response.status_code, code)
        hits = read_answer(PLATFORM.name, response, "results", 0, "hits")
        if not isinstance(hits, list):
            raise PlatformError(PLATFORM.name, response.status_code, "unexpected_answer")
        rows = [hit.get("document") for hit in hits if isinstance(hit, dict)]
        return documents(PLATFORM.name, response, owner, rows)


def connect(http: httpx.AsyncClient) -> Search:
    return Typesense(http, Settings.read())
