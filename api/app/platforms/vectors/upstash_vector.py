"""Upstash Vector, with a dense cosine index.

https://upstash.com/docs/vector/api/endpoints/upsert
https://upstash.com/docs/vector/api/endpoints/delete
https://upstash.com/docs/vector/api/endpoints/query
https://upstash.com/docs/vector/api/get-started (the key and the answer's `result`)"""

from collections.abc import Sequence
from dataclasses import dataclass
from uuid import UUID

import httpx
from pydantic import SecretStr, field_validator

from app.platforms import Platform, PlatformSettings, call, read_answer, secure_address
from app.platforms.vectors import Vectors, field, ids, key, record

PLATFORM = Platform(
    name="Upstash Vector",
    kind="backend",
    docs="https://upstash.com/docs/vector/api/endpoints/upsert",
    tested="fake",
)


class Settings(PlatformSettings):
    upstash_vector_rest_url: str
    upstash_vector_rest_token: SecretStr

    @field_validator("upstash_vector_rest_url")
    @classmethod
    def secure(cls, value: str) -> str:
        return secure_address(value)


@dataclass(frozen=True)
class UpstashVector:
    http: httpx.AsyncClient
    settings: Settings

    async def _call(self, method: str, path: str, values: object = None) -> httpx.Response:
        token = self.settings.upstash_vector_rest_token.get_secret_value()
        request = self.http.build_request(
            method,
            f"{self.settings.upstash_vector_rest_url}/{path}",
            json=values,
            headers={"Authorization": f"Bearer {token}"},
        )
        return await call(PLATFORM.name, self.http, request)

    async def add(self, owner: UUID, id: str, vector: Sequence[float]) -> None:
        row = {"id": key(owner, id).hex, "vector": list(vector), "metadata": record(owner, id)}
        response = await self._call("POST", "upsert", row)
        read_answer(PLATFORM.name, response, "result")

    async def remove(self, owner: UUID, id: str) -> None:
        await self._call("DELETE", "delete", {"ids": [key(owner, id).hex]})

    async def nearest(self, owner: UUID, vector: Sequence[float], limit: int) -> list[str]:
        values = {
            "vector": list(vector),
            "topK": limit,
            "filter": f"owner = '{owner}'",
            "includeMetadata": True,
        }
        response = await self._call("POST", "query", values)
        matches = read_answer(PLATFORM.name, response, "result")
        return ids(PLATFORM.name, response, owner, field(matches, "metadata"))


def connect(http: httpx.AsyncClient) -> Vectors:
    return UpstashVector(http, Settings.read())
