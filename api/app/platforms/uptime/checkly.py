"""Checkly: API checks that get an address."""

from dataclasses import dataclass
from urllib.parse import quote

import httpx
from pydantic import SecretStr

from app.platforms import Platform, PlatformSettings, call, read_answer, read_text
from app.platforms.uptime import Check, Monitor, entries

PLATFORM = Platform(
    name="Checkly",
    kind="devops",
    docs="https://api.checklyhq.com/openapi.json",
    tested="fake",
)


class Settings(PlatformSettings):
    checkly_api_key: SecretStr
    checkly_account_id: str


@dataclass(frozen=True)
class Checkly:
    http: httpx.AsyncClient
    settings: Settings

    async def create(self, url: str, name: str) -> str:
        check = {"name": name, "activated": True, "request": {"url": url, "method": "GET"}}
        response = await self._send("POST", "checks/api", check)
        return read_text(PLATFORM.name, response, "id")

    async def checks(self) -> list[Check]:
        response = await self._send("GET", "checks")
        found = read_answer(PLATFORM.name, response)
        # Browser checks and others have no address of their own.
        if isinstance(found, list):
            found = [e for e in found if isinstance(e, dict) and e.get("request")]
        return entries(
            PLATFORM.name,
            found,
            lambda e: Check(e["id"], e["request"]["url"], e["name"], None),
        )

    async def remove(self, id: str) -> None:
        await self._send("DELETE", f"checks/{quote(id, safe='')}")

    async def _send(self, method: str, path: str, body: object = None) -> httpx.Response:
        request = self.http.build_request(
            method,
            f"https://api.checklyhq.com/v1/{path}",
            json=body,
            headers={
                "Authorization": f"Bearer {self.settings.checkly_api_key.get_secret_value()}",
                "X-Checkly-Account": self.settings.checkly_account_id,
            },
        )
        return await call(PLATFORM.name, self.http, request)


def connect(http: httpx.AsyncClient) -> Monitor:
    return Checkly(http, Settings.read())
