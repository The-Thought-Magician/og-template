"""DigitalOcean Uptime: https checks from two regions."""

from dataclasses import dataclass
from urllib.parse import quote

import httpx
from pydantic import SecretStr

from app.platforms import Platform, PlatformSettings, call, read_answer, read_text
from app.platforms.uptime import Check, Monitor, entries

PLATFORM = Platform(
    name="DigitalOcean Uptime",
    kind="devops",
    docs="https://docs.digitalocean.com/reference/api/digitalocean/#tag/Uptime",
    tested="fake",
)


class Settings(PlatformSettings):
    digitalocean_uptime_token: SecretStr


@dataclass(frozen=True)
class DigitalOceanUptime:
    http: httpx.AsyncClient
    settings: Settings

    async def create(self, url: str, name: str) -> str:
        check = {
            "name": name,
            "type": "https" if url.startswith("https:") else "http",
            "target": url,
            "regions": ["us_east", "eu_west"],
            "enabled": True,
        }
        response = await self._send("POST", "checks", check)
        return read_text(PLATFORM.name, response, "check", "id")

    async def checks(self) -> list[Check]:
        response = await self._send("GET", "checks")
        return entries(
            PLATFORM.name,
            read_answer(PLATFORM.name, response, "checks"),
            lambda e: Check(e["id"], e["target"], e["name"], None),
        )

    async def remove(self, id: str) -> None:
        await self._send("DELETE", f"checks/{quote(id, safe='')}")

    async def _send(self, method: str, path: str, body: object = None) -> httpx.Response:
        token = self.settings.digitalocean_uptime_token.get_secret_value()
        request = self.http.build_request(
            method,
            f"https://api.digitalocean.com/v2/uptime/{path}",
            json=body,
            headers={"Authorization": f"Bearer {token}"},
        )
        return await call(PLATFORM.name, self.http, request)


def connect(http: httpx.AsyncClient) -> Monitor:
    return DigitalOceanUptime(http, Settings.read())
