"""StatusCake: HTTP uptime checks, every five minutes."""

from dataclasses import dataclass
from urllib.parse import quote

import httpx
from pydantic import SecretStr

from app.platforms import Platform, PlatformSettings, call, read_answer, read_text
from app.platforms.uptime import Check, Monitor, entries

PLATFORM = Platform(
    name="StatusCake",
    kind="devops",
    docs="https://developers.statuscake.com/api/",
    tested="fake",
)


class Settings(PlatformSettings):
    statuscake_api_token: SecretStr


@dataclass(frozen=True)
class StatusCake:
    http: httpx.AsyncClient
    settings: Settings

    async def create(self, url: str, name: str) -> str:
        check = {"name": name, "test_type": "HTTP", "website_url": url, "check_rate": "300"}
        response = await self._send("POST", "uptime", check)
        return read_text(PLATFORM.name, response, "data", "new_id")

    async def checks(self) -> list[Check]:
        response = await self._send("GET", "uptime")
        states = {"up": True, "down": False}
        return entries(
            PLATFORM.name,
            read_answer(PLATFORM.name, response, "data"),
            lambda e: Check(e["id"], e["website_url"], e["name"], states.get(e["status"])),
        )

    async def remove(self, id: str) -> None:
        await self._send("DELETE", f"uptime/{quote(id, safe='')}")

    async def _send(
        self, method: str, path: str, body: dict[str, str] | None = None
    ) -> httpx.Response:
        request = self.http.build_request(
            method,
            f"https://api.statuscake.com/v1/{path}",
            data=body,
            headers={
                "Authorization": f"Bearer {self.settings.statuscake_api_token.get_secret_value()}"
            },
        )
        return await call(PLATFORM.name, self.http, request)


def connect(http: httpx.AsyncClient) -> Monitor:
    return StatusCake(http, Settings.read())
