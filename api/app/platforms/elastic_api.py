"""The document and search requests that Elasticsearch and OpenSearch share."""

from dataclasses import dataclass
from uuid import UUID

import httpx

from app.platforms import PlatformError, call, read_answer, short_code
from app.platforms.search import Document, documents, key, record


@dataclass(frozen=True)
class ElasticApi:
    platform: str
    http: httpx.AsyncClient
    # The address of the index.
    index: str
    authorization: str

    async def _call(self, method: str, path: str, values: object = None) -> httpx.Response:
        request = self.http.build_request(
            method,
            f"{self.index}/{path}",
            json=values,
            headers={"Authorization": self.authorization},
        )
        return await call(
            self.platform, self.http, request, lambda answer: short_code(answer, ("result",))
        )

    async def add(self, owner: UUID, document: Document) -> None:
        path = f"_doc/{key(owner, document.id)}"
        response = await self._call("PUT", path, record(owner, document))
        read_answer(self.platform, response, "result")

    async def remove(self, owner: UUID, id: str) -> None:
        try:
            await self._call("DELETE", f"_doc/{key(owner, id)}")
        except PlatformError as error:
            if error.code != "not_found":
                raise

    async def find(self, owner: UUID, query: str, limit: int) -> list[Document]:
        words = {"multi_match": {"query": query, "fields": ["title", "text"]}}
        only_theirs = {"term": {"owner": str(owner)}}
        values = {"query": {"bool": {"must": words, "filter": only_theirs}}, "size": limit}
        response = await self._call("POST", "_search", values)
        hits = read_answer(self.platform, response, "hits", "hits")
        if not isinstance(hits, list):
            raise PlatformError(self.platform, response.status_code, "unexpected_answer")
        rows = [hit.get("_source") for hit in hits if isinstance(hit, dict)]
        return documents(self.platform, response, owner, rows)
