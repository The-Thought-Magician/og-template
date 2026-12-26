"""Azure AI Search. The index needs a key field `id`, searchable `title` and `text`, a
filterable `owner` and a `document_id`.

https://learn.microsoft.com/en-us/rest/api/searchservice/documents/index?view=rest-searchservice-2024-07-01
https://learn.microsoft.com/en-us/rest/api/searchservice/documents/search-post?view=rest-searchservice-2024-07-01"""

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
    name="Azure AI Search",
    kind="backend",
    docs="https://learn.microsoft.com/en-us/rest/api/searchservice/documents/index",
    tested="fake",
)


class Settings(PlatformSettings):
    azure_search_url: str
    azure_search_api_key: SecretStr
    azure_search_index: str

    @field_validator("azure_search_url")
    @classmethod
    def secure(cls, value: str) -> str:
        return secure_address(value)


@dataclass(frozen=True)
class AzureAiSearch:
    http: httpx.AsyncClient
    settings: Settings

    async def _call(self, method: str, url: str, values: object = None) -> httpx.Response:
        request = self.http.build_request(
            method,
            url,
            json=values,
            headers={"api-key": self.settings.azure_search_api_key.get_secret_value()},
        )
        return await call(PLATFORM.name, self.http, request)

    def _url(self, action: str) -> str:
        base = f"{self.settings.azure_search_url}/indexes('{self.settings.azure_search_index}')"
        return f"{base}/docs/{action}?api-version=2024-07-01"

    async def _change(self, change: dict[str, str]) -> None:
        response = await self._call("POST", self._url("search.index"), {"value": [change]})
        # The request can succeed and the one change in it fail.
        if read_answer(PLATFORM.name, response, "value", 0, "status") is not True:
            code = short_code(response, ("value", "0", "statusCode"))
            raise PlatformError(PLATFORM.name, response.status_code, code)

    async def add(self, owner: UUID, document: Document) -> None:
        row = {"@search.action": "upload", "id": key(owner, document.id)}
        await self._change(row | record(owner, document))

    async def remove(self, owner: UUID, id: str) -> None:
        await self._change({"@search.action": "delete", "id": key(owner, id)})

    async def find(self, owner: UUID, query: str, limit: int) -> list[Document]:
        values = {"search": query, "filter": f"owner eq '{owner}'", "top": limit}
        response = await self._call("POST", self._url("search.post.search"), values)
        rows = read_answer(PLATFORM.name, response, "value")
        return documents(PLATFORM.name, response, owner, rows)


def connect(http: httpx.AsyncClient) -> Search:
    return AzureAiSearch(http, Settings.read())
