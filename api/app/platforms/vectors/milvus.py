"""Milvus. The collection has a string primary key `id`, a `vector` field with the COSINE
metric, and `owner` and `vector_id` strings. MILVUS_TOKEN is an API key or user:password.

https://milvus.io/api-reference/restful/v2.5.x/v2/Vector%20%28v2%29/Upsert.md
https://milvus.io/api-reference/restful/v2.5.x/v2/Vector%20%28v2%29/Delete.md
https://milvus.io/api-reference/restful/v2.5.x/v2/Vector%20%28v2%29/Search.md"""

from collections.abc import Sequence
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
from app.platforms.vectors import Vectors, ids, key, record

PLATFORM = Platform(
    name="Milvus",
    kind="backend",
    docs="https://milvus.io/api-reference/restful/v2.5.x/v2/Vector%20%28v2%29/Upsert.md",
    tested="fake",
)


class Settings(PlatformSettings):
    milvus_url: str
    milvus_token: SecretStr
    milvus_collection: str

    @field_validator("milvus_url")
    @classmethod
    def secure(cls, value: str) -> str:
        return secure_address(value)


@dataclass(frozen=True)
class Milvus:
    http: httpx.AsyncClient
    settings: Settings

    async def _call(self, action: str, values: dict[str, object]) -> httpx.Response:
        request = self.http.build_request(
            "POST",
            f"{self.settings.milvus_url}/v2/vectordb/entities/{action}",
            json={"collectionName": self.settings.milvus_collection} | values,
            headers={"Authorization": f"Bearer {self.settings.milvus_token.get_secret_value()}"},
        )
        response = await call(PLATFORM.name, self.http, request)
        if read_answer(PLATFORM.name, response, "code") != 0:
            code = short_code(response, ("code",))
            raise PlatformError(PLATFORM.name, response.status_code, code)
        return response

    async def add(self, owner: UUID, id: str, vector: Sequence[float]) -> None:
        row = {"id": key(owner, id).hex, "vector": list(vector)} | record(owner, id)
        await self._call("upsert", {"data": [row]})

    async def remove(self, owner: UUID, id: str) -> None:
        await self._call("delete", {"filter": f'id in ["{key(owner, id).hex}"]'})

    async def nearest(self, owner: UUID, vector: Sequence[float], limit: int) -> list[str]:
        response = await self._call(
            "search",
            {
                "data": [list(vector)],
                "annsField": "vector",
                "filter": f'owner == "{owner}"',
                "limit": limit,
                "outputFields": ["owner", "vector_id"],
            },
        )
        rows = read_answer(PLATFORM.name, response, "data")
        return ids(PLATFORM.name, response, owner, rows)


def connect(http: httpx.AsyncClient) -> Vectors:
    return Milvus(http, Settings.read())
