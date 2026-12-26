"""Hyperping: monitors of a project."""

from dataclasses import dataclass
from urllib.parse import quote

import httpx
from pydantic import SecretStr

from app.platforms import Platform, PlatformSettings, call, read_answer, read_text
from app.platforms.uptime import Check, Monitor, entries

PLATFORM = Platform(
    name="Hyperping",
    kind="devops",
    docs="https://hyperping.com/docs/api/monitors",
    tested="fake",
)


class Settings(PlatformSettings):
    hyperping_api_key: SecretStr


@dataclass(frozen=True)
class Hyperping:
    http: httpx.AsyncClient
    settings: Settings

    async def create(self, url: str, name: str) -> str:
        response = await self._send("POST", "monitors", {"name": name, "url": url})
        return read_text(PLATFORM.name, response, "uuid")

    async def checks(self) -> list[Check]:
        response = await self._send("GET", "monitors")
        states = {"up": True, "down": False}
        return entries(
            PLATFORM.name,
            read_answer(PLATFORM.name, response),
            lambda e: Check(e["uuid"], e["url"], e["name"], states.get(e["status"])),
        )

    async def remove(self, id: str) -> None:
        await self._send("DELETE", f"monitors/{quote(id, safe='')}")

    async def _send(self, method: str, path: str, body: object = None) -> httpx.Response:
        request = self.http.build_request(
            method,
            f"https://api.hyperping.io/v1/{path}",
            json=body,
            headers={
                "Authorization": f"Bearer {self.settings.hyperping_api_key.get_secret_value()}"
            },
        )
        return await call(PLATFORM.name, self.http, request)


def connect(http: httpx.AsyncClient) -> Monitor:
    return Hyperping(http, Settings.read())
