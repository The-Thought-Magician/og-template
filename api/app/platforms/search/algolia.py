"""Algolia. Before the first search, add `filterOnly(owner)` to attributesForFaceting.

https://www.algolia.com/doc/rest-api/search/add-or-update-object
https://www.algolia.com/doc/rest-api/search/delete-object
https://www.algolia.com/doc/rest-api/search/search-single-index"""

from dataclasses import dataclass
from uuid import UUID

import httpx
from pydantic import SecretStr

from app.platforms import Platform, PlatformSettings, call, read_answer
from app.platforms.search import Document, Search, documents, key, record

PLATFORM = Platform(
    name="Algolia",
    kind="backend",
    docs="https://www.algolia.com/doc/rest-api/search/add-or-update-object",
    tested="fake",
)


class Settings(PlatformSettings):
    algolia_app_id: str
    algolia_api_key: SecretStr
    algolia_index: str


@dataclass(frozen=True)
class Algolia:
    http: httpx.AsyncClient
    settings: Settings

    async def _call(self, method: str, url: str, values: object = None) -> httpx.Response:
        request = self.http.build_request(
            method,
            url,
            json=values,
            headers={
                "x-algolia-application-id": self.settings.algolia_app_id,
                "x-algolia-api-key": self.settings.algolia_api_key.get_secret_value(),
            },
        )
        return await call(PLATFORM.name, self.http, request)

    def _url(self, host: str, path: str) -> str:
        app = self.settings.algolia_app_id
        return f"https://{app}{host}/1/indexes/{self.settings.algolia_index}/{path}"

    async def add(self, owner: UUID, document: Document) -> None:
        url = self._url(".algolia.net", key(owner, document.id))
        response = await self._call("PUT", url, record(owner, document))
        read_answer(PLATFORM.name, response, "objectID")

    async def remove(self, owner: UUID, id: str) -> None:
        await self._call("DELETE", self._url(".algolia.net", key(owner, id)))

    async def find(self, owner: UUID, query: str, limit: int) -> list[Document]:
        values = {"query": query, "filters": f'owner:"{owner}"', "hitsPerPage": limit}
        response = await self._call("POST", self._url("-dsn.algolia.net", "query"), values)
        rows = read_answer(PLATFORM.name, response, "hits")
        return documents(PLATFORM.name, response, owner, rows)


def connect(http: httpx.AsyncClient) -> Search:
    return Algolia(http, Settings.read())
