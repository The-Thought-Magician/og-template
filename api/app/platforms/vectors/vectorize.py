"""Cloudflare Vectorize, with a cosine index. Before the first vector, make a string metadata
index on `owner`, or the filter matches nothing.

https://developers.cloudflare.com/api/resources/vectorize/subresources/indexes/methods/upsert/
https://developers.cloudflare.com/api/resources/vectorize/subresources/indexes/methods/delete_by_ids/
https://developers.cloudflare.com/api/resources/vectorize/subresources/indexes/methods/query/
https://developers.cloudflare.com/vectorize/reference/metadata-filtering/"""

import json
from collections.abc import Sequence
from dataclasses import dataclass
from uuid import UUID

import httpx
from pydantic import SecretStr

from app.platforms import Platform, PlatformError, PlatformSettings, call, read_answer, short_code
from app.platforms.vectors import Vectors, field, ids, key, record

PLATFORM = Platform(
    name="Cloudflare Vectorize",
    kind="backend",
    docs="https://developers.cloudflare.com/api/resources/vectorize/subresources/indexes/methods/upsert/",
    tested="fake",
)


class Settings(PlatformSettings):
    cloudflare_account_id: str
    cloudflare_api_token: SecretStr
    vectorize_index: str


@dataclass(frozen=True)
class Vectorize:
    http: httpx.AsyncClient
    settings: Settings

    async def _call(
        self, action: str, content: str, kind: str = "application/json"
    ) -> httpx.Response:
        s = self.settings
        account = f"https://api.cloudflare.com/client/v4/accounts/{s.cloudflare_account_id}"
        request = self.http.build_request(
            "POST",
            f"{account}/vectorize/v2/indexes/{s.vectorize_index}/{action}",
            content=content,
            headers={
                "Authorization": f"Bearer {s.cloudflare_api_token.get_secret_value()}",
                "Content-Type": kind,
            },
        )
        response = await call(PLATFORM.name, self.http, request)
        if read_answer(PLATFORM.name, response, "success") is not True:
            code = short_code(response, ("errors", "0", "code"))
            raise PlatformError(PLATFORM.name, response.status_code, code)
        return response

    async def add(self, owner: UUID, id: str, vector: Sequence[float]) -> None:
        row = {"id": key(owner, id).hex, "values": list(vector), "metadata": record(owner, id)}
        # One JSON object on each line, so one vector is one line.
        await self._call("upsert", json.dumps(row), "application/x-ndjson")

    async def remove(self, owner: UUID, id: str) -> None:
        await self._call("delete_by_ids", json.dumps({"ids": [key(owner, id).hex]}))

    async def nearest(self, owner: UUID, vector: Sequence[float], limit: int) -> list[str]:
        values = {
            "vector": list(vector),
            "topK": limit,
            "filter": {"owner": str(owner)},
            "returnMetadata": "all",
        }
        response = await self._call("query", json.dumps(values))
        matches = read_answer(PLATFORM.name, response, "result", "matches")
        return ids(PLATFORM.name, response, owner, field(matches, "metadata"))


def connect(http: httpx.AsyncClient) -> Vectors:
    return Vectorize(http, Settings.read())
