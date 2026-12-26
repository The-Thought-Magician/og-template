"""Weaviate. The collection takes your own vectors (cosine), and `owner` and `vector_id` are
text with `field` tokenization.

https://docs.weaviate.io/weaviate/manage-objects/import
https://docs.weaviate.io/weaviate/manage-objects/delete
https://docs.weaviate.io/weaviate/api/graphql/filters
https://github.com/weaviate/weaviate/blob/main/openapi-specs/schema.json"""

import json
from collections.abc import Sequence
from dataclasses import dataclass
from uuid import UUID

import httpx
from pydantic import Field, SecretStr, field_validator

from app.platforms import (
    Platform,
    PlatformError,
    PlatformSettings,
    call,
    read_answer,
    secure_address,
)
from app.platforms.vectors import Vectors, ids, key, record

PLATFORM = Platform(
    name="Weaviate",
    kind="backend",
    docs="https://docs.weaviate.io/weaviate/manage-objects/import",
    tested="fake",
)


class Settings(PlatformSettings):
    weaviate_url: str
    weaviate_api_key: SecretStr
    weaviate_collection: str = Field(pattern=r"^[A-Z][_0-9A-Za-z]*$")

    @field_validator("weaviate_url")
    @classmethod
    def secure(cls, value: str) -> str:
        return secure_address(value)


@dataclass(frozen=True)
class Weaviate:
    http: httpx.AsyncClient
    settings: Settings

    async def _call(self, method: str, path: str, values: object = None) -> httpx.Response:
        request = self.http.build_request(
            method,
            f"{self.settings.weaviate_url}/v1{path}",
            json=values,
            headers={
                "Authorization": f"Bearer {self.settings.weaviate_api_key.get_secret_value()}"
            },
        )
        return await call(PLATFORM.name, self.http, request)

    async def add(self, owner: UUID, id: str, vector: Sequence[float]) -> None:
        row = {
            "class": self.settings.weaviate_collection,
            "id": str(key(owner, id)),
            "vector": list(vector),
            "properties": record(owner, id),
        }
        response = await self._call("POST", "/batch/objects", {"objects": [row]})
        # A batch answers 200 even when an object in it was refused.
        result = read_answer(PLATFORM.name, response, 0, "result")
        if not isinstance(result, dict) or result.get("errors"):
            raise PlatformError(PLATFORM.name, response.status_code, "refused")

    async def remove(self, owner: UUID, id: str) -> None:
        path = f"/objects/{self.settings.weaviate_collection}/{key(owner, id)}"
        try:
            await self._call("DELETE", path)
        except PlatformError as error:
            if error.http_status != 404:
                raise

    async def nearest(self, owner: UUID, vector: Sequence[float], limit: int) -> list[str]:
        collection = self.settings.weaviate_collection
        # GraphQL has its values in the text. Each is a number or a UUID, so none can end early.
        where = f'{{path: ["owner"], operator: Equal, valueText: "{owner}"}}'
        near = f"{{vector: {json.dumps(list(vector))}}}"
        arguments = f"nearVector: {near}, where: {where}, limit: {int(limit)}"
        query = f"{{ Get {{ {collection}({arguments}) {{ owner vector_id }} }} }}"
        response = await self._call("POST", "/graphql", {"query": query})
        rows = read_answer(PLATFORM.name, response, "data", "Get", collection)
        return ids(PLATFORM.name, response, owner, rows)


def connect(http: httpx.AsyncClient) -> Vectors:
    return Weaviate(http, Settings.read())
