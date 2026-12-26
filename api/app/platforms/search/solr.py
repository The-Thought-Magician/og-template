"""Apache Solr. The collection needs `owner` and `document_id` as strings, and `title` and
`text` as single-valued text. `uf=-*` stops the words from naming a field or nesting a query.

https://solr.apache.org/guide/solr/latest/indexing-guide/indexing-with-update-handlers.html
https://solr.apache.org/guide/solr/latest/query-guide/json-request-api.html
https://solr.apache.org/guide/solr/latest/query-guide/json-query-dsl.html
https://solr.apache.org/guide/solr/latest/query-guide/edismax-query-parser.html"""

from dataclasses import dataclass
from uuid import UUID

import httpx
from pydantic import SecretStr, field_validator

from app.platforms import (
    Platform,
    PlatformError,
    PlatformSettings,
    basic,
    call,
    read_answer,
    secure_address,
    short_code,
)
from app.platforms.search import Document, Search, documents, key, record

PLATFORM = Platform(
    name="Apache Solr",
    kind="backend",
    docs="https://solr.apache.org/guide/solr/latest/query-guide/json-request-api.html",
    tested="fake",
)


class Settings(PlatformSettings):
    solr_url: str
    solr_collection: str
    # Only needed when the server has authentication on.
    solr_username: str | None = None
    solr_password: SecretStr | None = None

    @field_validator("solr_url")
    @classmethod
    def secure(cls, value: str) -> str:
        return secure_address(value)


@dataclass(frozen=True)
class Solr:
    http: httpx.AsyncClient
    settings: Settings

    async def _call(self, path: str, values: object) -> httpx.Response:
        headers = {}
        user, password = self.settings.solr_username, self.settings.solr_password
        if user and password:
            headers["Authorization"] = basic(user, password.get_secret_value())
        url = f"{self.settings.solr_url}/solr/{self.settings.solr_collection}/{path}"
        request = self.http.build_request("POST", url, json=values, headers=headers)
        response = await call(PLATFORM.name, self.http, request)
        if read_answer(PLATFORM.name, response, "responseHeader", "status") != 0:
            code = short_code(response, ("responseHeader", "status"))
            raise PlatformError(PLATFORM.name, response.status_code, code)
        return response

    async def add(self, owner: UUID, document: Document) -> None:
        row = {"id": key(owner, document.id)} | record(owner, document)
        await self._call("update?commit=true", [row])

    async def remove(self, owner: UUID, id: str) -> None:
        await self._call("update?commit=true", {"delete": {"id": key(owner, id)}})

    async def find(self, owner: UUID, query: str, limit: int) -> list[Document]:
        values = {
            "query": {"edismax": {"query": query, "qf": "title text", "uf": "-*"}},
            "filter": f"{{!term f=owner}}{owner}",
            "limit": limit,
        }
        response = await self._call("query", values)
        rows = read_answer(PLATFORM.name, response, "response", "docs")
        return documents(PLATFORM.name, response, owner, rows)


def connect(http: httpx.AsyncClient) -> Search:
    return Solr(http, Settings.read())
