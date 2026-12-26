"""Qdrant. Make the collection with cosine distance and a payload index on `owner`.

https://api.qdrant.tech/api-reference/points/upsert-points
https://api.qdrant.tech/api-reference/points/delete-points
https://api.qdrant.tech/api-reference/search/query-points"""

from collections.abc import Sequence
from dataclasses import dataclass
from uuid import UUID

import httpx
from pydantic import SecretStr, field_validator

from app.platforms import Platform, PlatformSettings, call, read_answer, secure_address
from app.platforms.vectors import Vectors, field, ids, key, record

PLATFORM = Platform(
    name="Qdrant",
    kind="backend",
    docs="https://api.qdrant.tech/api-reference/points/upsert-points",
    tested="fake",
)


class Settings(PlatformSettings):
    qdrant_url: str
    qdrant_api_key: SecretStr
    qdrant_collection: str

    @field_validator("qdrant_url")
    @classmethod
    def secure(cls, value: str) -> str:
        return secure_address(value)


@dataclass(frozen=True)
class Qdrant:
    http: httpx.AsyncClient
    settings: Settings

    async def _call(self, method: str, path: str, values: object = None) -> httpx.Response:
        request = self.http.build_request(
            method,
            f"{self.settings.qdrant_url}/collections/{self.settings.qdrant_collection}/points{path}",
            json=values,
            headers={"api-key": self.settings.qdrant_api_key.get_secret_value()},
        )
        return await call(PLATFORM.name, self.http, request)

    async def add(self, owner: UUID, id: str, vector: Sequence[float]) -> None:
        point = {"id": str(key(owner, id)), "vector": list(vector), "payload": record(owner, id)}
        response = await self._call("PUT", "?wait=true", {"points": [point]})
        read_answer(PLATFORM.name, response, "result", "status")

    async def remove(self, owner: UUID, id: str) -> None:
        await self._call("POST", "/delete?wait=true", {"points": [str(key(owner, id))]})

    async def nearest(self, owner: UUID, vector: Sequence[float], limit: int) -> list[str]:
        theirs = {"must": [{"key": "owner", "match": {"value": str(owner)}}]}
        values = {"query": list(vector), "filter": theirs, "limit": limit, "with_payload": True}
        response = await self._call("POST", "/query", values)
        points = read_answer(PLATFORM.name, response, "result", "points")
        return ids(PLATFORM.name, response, owner, field(points, "payload"))


def connect(http: httpx.AsyncClient) -> Vectors:
    return Qdrant(http, Settings.read())
