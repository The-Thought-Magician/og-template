"""Chroma. Make the collection with the cosine space, and give its id, not its name.

https://docs.trychroma.com/reference/chroma-api/record/upsert-records
https://docs.trychroma.com/reference/chroma-api/record/delete-records
https://docs.trychroma.com/reference/chroma-api/record/query-collection"""

from collections.abc import Sequence
from dataclasses import dataclass
from uuid import UUID

import httpx
from pydantic import SecretStr, field_validator

from app.platforms import Platform, PlatformSettings, call, read_answer, secure_address
from app.platforms.vectors import Vectors, ids, key, record

PLATFORM = Platform(
    name="Chroma",
    kind="backend",
    docs="https://docs.trychroma.com/reference/chroma-api/record/upsert-records",
    tested="fake",
)


class Settings(PlatformSettings):
    chroma_url: str
    # Not needed by a server without authentication.
    chroma_api_key: SecretStr | None = None
    chroma_tenant: str
    chroma_database: str
    chroma_collection_id: str

    @field_validator("chroma_url")
    @classmethod
    def secure(cls, value: str) -> str:
        return secure_address(value)


@dataclass(frozen=True)
class Chroma:
    http: httpx.AsyncClient
    settings: Settings

    async def _call(self, action: str, values: object) -> httpx.Response:
        headers = {}
        if self.settings.chroma_api_key:
            headers["x-chroma-token"] = self.settings.chroma_api_key.get_secret_value()
        s = self.settings
        database = f"{s.chroma_url}/api/v2/tenants/{s.chroma_tenant}/databases/{s.chroma_database}"
        url = f"{database}/collections/{s.chroma_collection_id}/{action}"
        request = self.http.build_request("POST", url, json=values, headers=headers)
        return await call(PLATFORM.name, self.http, request)

    async def add(self, owner: UUID, id: str, vector: Sequence[float]) -> None:
        values = {
            "ids": [key(owner, id).hex],
            "embeddings": [list(vector)],
            "metadatas": [record(owner, id)],
        }
        await self._call("upsert", values)

    async def remove(self, owner: UUID, id: str) -> None:
        await self._call("delete", {"ids": [key(owner, id).hex]})

    async def nearest(self, owner: UUID, vector: Sequence[float], limit: int) -> list[str]:
        values = {
            "query_embeddings": [list(vector)],
            "where": {"owner": str(owner)},
            "n_results": limit,
            "include": ["metadatas"],
        }
        response = await self._call("query", values)
        rows = read_answer(PLATFORM.name, response, "metadatas", 0)
        return ids(PLATFORM.name, response, owner, rows)


def connect(http: httpx.AsyncClient) -> Vectors:
    return Chroma(http, Settings.read())
