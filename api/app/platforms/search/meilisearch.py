"""Meilisearch. Before the first search, add `owner` to the index's filterableAttributes.

https://www.meilisearch.com/docs/reference/api/documents/add-or-replace-documents
https://www.meilisearch.com/docs/reference/api/documents/delete-documents-by-batch
https://www.meilisearch.com/docs/reference/api/search/search-with-post"""

from dataclasses import dataclass
from uuid import UUID

import httpx
from pydantic import SecretStr, field_validator

from app.platforms import Platform, PlatformSettings, call, read_answer, secure_address
from app.platforms.search import Document, Search, documents, key, record

PLATFORM = Platform(
    name="Meilisearch",
    kind="backend",
    docs="https://www.meilisearch.com/docs/reference/api/documents/add-or-replace-documents",
    tested="fake",
)


class Settings(PlatformSettings):
    meilisearch_url: str
    meilisearch_api_key: SecretStr
    meilisearch_index: str

    @field_validator("meilisearch_url")
    @classmethod
    def secure(cls, value: str) -> str:
        return secure_address(value)


@dataclass(frozen=True)
class Meilisearch:
    http: httpx.AsyncClient
    settings: Settings

    async def _call(self, method: str, url: str, values: object = None) -> httpx.Response:
        request = self.http.build_request(
            method,
            url,
            json=values,
            headers={
                "Authorization": f"Bearer {self.settings.meilisearch_api_key.get_secret_value()}"
            },
        )
        return await call(PLATFORM.name, self.http, request)

    def _url(self, path: str) -> str:
        index = self.settings.meilisearch_index
        return f"{self.settings.meilisearch_url}/indexes/{index}/{path}"

    async def add(self, owner: UUID, document: Document) -> None:
        row = {"id": key(owner, document.id)} | record(owner, document)
        response = await self._call("POST", self._url("documents?primaryKey=id"), [row])
        read_answer(PLATFORM.name, response, "taskUid")

    async def remove(self, owner: UUID, id: str) -> None:
        await self._call("POST", self._url("documents/delete-batch"), [key(owner, id)])

    async def find(self, owner: UUID, query: str, limit: int) -> list[Document]:
        values = {"q": query, "filter": f'owner = "{owner}"', "limit": limit}
        response = await self._call("POST", self._url("search"), values)
        rows = read_answer(PLATFORM.name, response, "hits")
        return documents(PLATFORM.name, response, owner, rows)


def connect(http: httpx.AsyncClient) -> Search:
    return Meilisearch(http, Settings.read())
