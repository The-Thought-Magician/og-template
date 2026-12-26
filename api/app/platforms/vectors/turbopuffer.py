"""turbopuffer, in one namespace. TURBOPUFFER_REGION is a name such as aws-us-west-2.

https://turbopuffer.com/docs/write
https://turbopuffer.com/docs/query
https://turbopuffer.com/docs/auth
https://turbopuffer.com/docs/regions"""

from collections.abc import Sequence
from dataclasses import dataclass
from uuid import UUID

import httpx
from pydantic import Field, SecretStr

from app.platforms import Platform, PlatformSettings, call, read_answer
from app.platforms.vectors import Vectors, ids, key, record

PLATFORM = Platform(
    name="turbopuffer",
    kind="backend",
    docs="https://turbopuffer.com/docs/write",
    tested="fake",
)


class Settings(PlatformSettings):
    turbopuffer_api_key: SecretStr
    turbopuffer_region: str = Field(pattern=r"^[a-z0-9-]+$")
    turbopuffer_namespace: str


@dataclass(frozen=True)
class Turbopuffer:
    http: httpx.AsyncClient
    settings: Settings

    async def _call(self, path: str, values: object) -> httpx.Response:
        request = self.http.build_request(
            "POST",
            f"https://{self.settings.turbopuffer_region}.turbopuffer.com/v2/namespaces/{self.settings.turbopuffer_namespace}{path}",
            json=values,
            headers={
                "Authorization": f"Bearer {self.settings.turbopuffer_api_key.get_secret_value()}"
            },
        )
        return await call(PLATFORM.name, self.http, request)

    async def add(self, owner: UUID, id: str, vector: Sequence[float]) -> None:
        row = {"id": key(owner, id).hex, "vector": list(vector)} | record(owner, id)
        values = {"distance_metric": "cosine_distance", "upsert_rows": [row]}
        response = await self._call("", values)
        read_answer(PLATFORM.name, response, "rows_affected")

    async def remove(self, owner: UUID, id: str) -> None:
        await self._call("", {"deletes": [key(owner, id).hex]})

    async def nearest(self, owner: UUID, vector: Sequence[float], limit: int) -> list[str]:
        values = {
            "rank_by": ["vector", "ANN", list(vector)],
            "filters": ["owner", "Eq", str(owner)],
            "limit": limit,
            "include_attributes": ["owner", "vector_id"],
        }
        response = await self._call("/query", values)
        rows = read_answer(PLATFORM.name, response, "rows")
        return ids(PLATFORM.name, response, owner, rows)


def connect(http: httpx.AsyncClient) -> Vectors:
    return Turbopuffer(http, Settings.read())
