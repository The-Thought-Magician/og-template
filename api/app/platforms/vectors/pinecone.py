"""Pinecone, with one namespace for each owner. PINECONE_HOST is the index's own https address.

https://docs.pinecone.io/reference/api/2026-10/data-plane/upsert
https://docs.pinecone.io/reference/api/2026-10/data-plane/delete
https://docs.pinecone.io/reference/api/2026-10/data-plane/query"""

from collections.abc import Sequence
from dataclasses import dataclass
from uuid import UUID

import httpx
from pydantic import SecretStr, field_validator

from app.platforms import Platform, PlatformSettings, call, read_answer, secure_address
from app.platforms.vectors import Vectors, field, ids, key, record

PLATFORM = Platform(
    name="Pinecone",
    kind="backend",
    docs="https://docs.pinecone.io/reference/api/2026-10/data-plane/upsert",
    tested="fake",
)


class Settings(PlatformSettings):
    pinecone_host: str
    pinecone_api_key: SecretStr

    @field_validator("pinecone_host")
    @classmethod
    def secure(cls, value: str) -> str:
        return secure_address(value)


@dataclass(frozen=True)
class Pinecone:
    http: httpx.AsyncClient
    settings: Settings

    async def _call(self, path: str, values: object) -> httpx.Response:
        request = self.http.build_request(
            "POST",
            f"{self.settings.pinecone_host}{path}",
            json=values,
            headers={
                "Api-Key": self.settings.pinecone_api_key.get_secret_value(),
                "X-Pinecone-Api-Version": "2026-10",
            },
        )
        return await call(PLATFORM.name, self.http, request)

    async def add(self, owner: UUID, id: str, vector: Sequence[float]) -> None:
        row = {"id": key(owner, id).hex, "values": list(vector), "metadata": record(owner, id)}
        values = {"vectors": [row], "namespace": str(owner)}
        response = await self._call("/vectors/upsert", values)
        read_answer(PLATFORM.name, response, "upsertedCount")

    async def remove(self, owner: UUID, id: str) -> None:
        values = {"ids": [key(owner, id).hex], "namespace": str(owner)}
        await self._call("/vectors/delete", values)

    async def nearest(self, owner: UUID, vector: Sequence[float], limit: int) -> list[str]:
        values = {
            "vector": list(vector),
            "topK": limit,
            "namespace": str(owner),
            "includeMetadata": True,
        }
        response = await self._call("/query", values)
        matches = read_answer(PLATFORM.name, response, "matches")
        return ids(PLATFORM.name, response, owner, field(matches, "metadata"))


def connect(http: httpx.AsyncClient) -> Vectors:
    return Pinecone(http, Settings.read())
