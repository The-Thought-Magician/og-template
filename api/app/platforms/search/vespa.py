"""Vespa. The schema needs `owner` and `document_id` as string attributes, and `title` and
`text` in its default fieldset. VESPA_TOKEN is for a Vespa Cloud token endpoint.

https://docs.vespa.ai/en/reference/api/document-v1.html
https://docs.vespa.ai/en/querying/query-api.html
https://docs.vespa.ai/en/reference/querying/yql.html (userQuery)"""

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
    name="Vespa",
    kind="backend",
    docs="https://docs.vespa.ai/en/reference/api/document-v1.html",
    tested="fake",
)


class Settings(PlatformSettings):
    vespa_url: str
    vespa_namespace: str
    vespa_doctype: str
    vespa_token: SecretStr | None = None

    @field_validator("vespa_url")
    @classmethod
    def secure(cls, value: str) -> str:
        return secure_address(value)


@dataclass(frozen=True)
class Vespa:
    http: httpx.AsyncClient
    settings: Settings

    async def _call(self, method: str, path: str, values: object = None) -> httpx.Response:
        headers = {}
        if self.settings.vespa_token:
            headers["Authorization"] = f"Bearer {self.settings.vespa_token.get_secret_value()}"
        url = f"{self.settings.vespa_url}/{path}"
        request = self.http.build_request(method, url, json=values, headers=headers)
        return await call(PLATFORM.name, self.http, request)

    def _document(self, owner: UUID, id: str) -> str:
        space, doctype = self.settings.vespa_namespace, self.settings.vespa_doctype
        return f"document/v1/{space}/{doctype}/docid/{key(owner, id)}"

    async def add(self, owner: UUID, document: Document) -> None:
        path = self._document(owner, document.id)
        response = await self._call("POST", path, {"fields": record(owner, document)})
        read_answer(PLATFORM.name, response, "id")

    async def remove(self, owner: UUID, id: str) -> None:
        await self._call("DELETE", self._document(owner, id))

    async def find(self, owner: UUID, query: str, limit: int) -> list[Document]:
        # userQuery() is the words of `query`, parsed on their own and joined to the filter.
        source = self.settings.vespa_doctype
        yql = f'select * from {source} where owner contains "{owner}" and userQuery()'
        response = await self._call("POST", "search/", {"yql": yql, "query": query, "hits": limit})
        code = short_code(response, ("root", "errors", "0", "code"))
        if code:
            raise PlatformError(PLATFORM.name, response.status_code, code)
        root = read_answer(PLATFORM.name, response, "root")
        if not isinstance(root, dict):
            raise PlatformError(PLATFORM.name, response.status_code, "unexpected_answer")
        hits = root.get("children", [])
        rows = [hit.get("fields") for hit in hits if isinstance(hit, dict)]
        return documents(PLATFORM.name, response, owner, rows)


def connect(http: httpx.AsyncClient) -> Search:
    return Vespa(http, Settings.read())
