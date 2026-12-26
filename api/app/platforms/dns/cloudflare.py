"""Cloudflare DNS. A change is a partial update, so the proxy setting, comment and tags stay.
A TTL of 1 is Cloudflare's "automatic".
"""

from dataclasses import dataclass

import httpx
from pydantic import SecretStr

from app.platforms import Platform, PlatformError, PlatformSettings, call, read_answer
from app.platforms.dns import Dns, PerRecord, Record, absolute, relative

PLATFORM = Platform(
    name="Cloudflare DNS",
    kind="devops",
    docs="https://developers.cloudflare.com/api/resources/dns/subresources/records/methods/list/",
    tested="fake",
)


class Settings(PlatformSettings):
    cloudflare_dns_token: SecretStr
    cloudflare_zone_id: str


@dataclass(frozen=True)
class Cloudflare(PerRecord):
    http: httpx.AsyncClient
    settings: Settings

    async def _send(self, method: str, path: str = "", body: object = None) -> httpx.Response:
        zone = self.settings.cloudflare_zone_id
        token = self.settings.cloudflare_dns_token.get_secret_value()
        request = self.http.build_request(
            method,
            f"https://api.cloudflare.com/client/v4/zones/{zone}/dns_records{path}",
            json=body,
            headers={"Authorization": f"Bearer {token}"},
        )
        response = await call(PLATFORM.name, self.http, request)
        if read_answer(PLATFORM.name, response, "success") is not True:
            raise PlatformError(PLATFORM.name, response.status_code, "refused")
        return response

    async def records(self, zone: str) -> list[Record]:
        found: list[Record] = []
        page, pages = 1, 1
        while page <= pages:
            response = await self._send("GET", f"?page={page}&per_page=100")
            try:
                answer = response.json()
                pages = int(answer["result_info"]["total_pages"])
                found += [
                    Record(
                        relative(row["name"], zone),
                        row["type"],
                        row["content"],
                        row["ttl"],
                        row.get("priority") if row["type"] == "MX" else None,
                        row["id"],
                    )
                    for row in answer["result"]
                ]
            except (ValueError, LookupError, TypeError):
                raise PlatformError(
                    PLATFORM.name, response.status_code, "unexpected_answer"
                ) from None
            page += 1
        return found

    async def create(self, zone: str, record: Record) -> None:
        body: dict[str, object] = {
            "type": record.type,
            "name": absolute(record.name, zone),
            "content": record.value,
            "ttl": record.ttl or 1,
        }
        if record.priority is not None:
            body["priority"] = record.priority
        await self._send("POST", "", body)

    async def update(self, zone: str, before: Record, after: Record) -> None:
        body: dict[str, object] = {"content": after.value}
        if after.ttl:
            body["ttl"] = after.ttl
        if after.priority is not None:
            body["priority"] = after.priority
        await self._send("PATCH", f"/{before.ref}", body)

    async def delete(self, zone: str, record: Record) -> None:
        await self._send("DELETE", f"/{record.ref}")


def connect(http: httpx.AsyncClient) -> Dns:
    return Cloudflare(http, Settings.read())
