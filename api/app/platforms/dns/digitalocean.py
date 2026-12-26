"""DigitalOcean DNS. A change is a partial update."""

from dataclasses import dataclass

import httpx
from pydantic import SecretStr

from app.platforms import Platform, PlatformError, PlatformSettings, call
from app.platforms.dns import Dns, PerRecord, Record

PLATFORM = Platform(
    name="DigitalOcean DNS",
    kind="devops",
    docs="https://docs.digitalocean.com/reference/api/reference/domain-records/",
    tested="fake",
)


class Settings(PlatformSettings):
    digitalocean_token: SecretStr


@dataclass(frozen=True)
class DigitalOcean(PerRecord):
    http: httpx.AsyncClient
    settings: Settings

    async def _send(self, method: str, url: str, body: object = None) -> httpx.Response:
        token = self.settings.digitalocean_token.get_secret_value()
        request = self.http.build_request(
            method, url, json=body, headers={"Authorization": f"Bearer {token}"}
        )
        return await call(PLATFORM.name, self.http, request)

    def _url(self, zone: str, record: str = "") -> str:
        return f"https://api.digitalocean.com/v2/domains/{zone}/records{record}"

    async def records(self, zone: str) -> list[Record]:
        found: list[Record] = []
        url = f"{self._url(zone)}?per_page=200"
        while url:
            response = await self._send("GET", url)
            try:
                answer = response.json()
                found += [
                    Record(
                        row["name"],
                        row["type"],
                        row["data"],
                        row["ttl"],
                        row["priority"] if row["type"] == "MX" else None,
                        str(row["id"]),
                    )
                    for row in answer["domain_records"]
                ]
                url = str(answer["links"].get("pages", {}).get("next", ""))
            except (ValueError, LookupError, TypeError, AttributeError):
                raise PlatformError(
                    PLATFORM.name, response.status_code, "unexpected_answer"
                ) from None
            # The next page's address comes from the answer, so the token must not follow it away.
            if url and not url.startswith("https://api.digitalocean.com/"):
                raise PlatformError(PLATFORM.name, response.status_code, "unexpected_answer")
        return found

    def _body(self, record: Record) -> dict[str, object]:
        body: dict[str, object] = {"type": record.type, "data": record.value}
        if record.ttl:
            body["ttl"] = record.ttl
        if record.priority is not None:
            body["priority"] = record.priority
        return body

    async def create(self, zone: str, record: Record) -> None:
        await self._send("POST", self._url(zone), self._body(record) | {"name": record.name})

    async def update(self, zone: str, before: Record, after: Record) -> None:
        await self._send("PATCH", self._url(zone, f"/{before.ref}"), self._body(after))

    async def delete(self, zone: str, record: Record) -> None:
        await self._send("DELETE", self._url(zone, f"/{record.ref}"))


def connect(http: httpx.AsyncClient) -> Dns:
    return DigitalOcean(http, Settings.read())
