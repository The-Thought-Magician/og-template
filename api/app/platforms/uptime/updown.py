"""updown.io: checks of an account, with its API key in a header."""

from dataclasses import dataclass
from urllib.parse import quote

import httpx
from pydantic import SecretStr

from app.platforms import Platform, PlatformError, PlatformSettings, call, read_answer, read_text
from app.platforms.uptime import Check, Monitor, entries

PLATFORM = Platform(
    name="updown.io",
    kind="devops",
    docs="https://updown.io/api",
    tested="fake",
)


class Settings(PlatformSettings):
    updown_api_key: SecretStr


@dataclass(frozen=True)
class Updown:
    http: httpx.AsyncClient
    settings: Settings

    async def create(self, url: str, name: str) -> str:
        response = await self._send("POST", "checks", {"url": url, "alias": name})
        return read_text(PLATFORM.name, response, "token")

    async def checks(self) -> list[Check]:
        response = await self._send("GET", "checks")
        return entries(
            PLATFORM.name,
            read_answer(PLATFORM.name, response),
            lambda e: Check(e["token"], e["url"], e["alias"] or "", not e["down"]),
        )

    async def remove(self, id: str) -> None:
        response = await self._send("DELETE", f"checks/{quote(id, safe='')}")
        if read_answer(PLATFORM.name, response, "deleted") is not True:
            raise PlatformError(PLATFORM.name, response.status_code, "refused")

    async def _send(
        self, method: str, path: str, body: dict[str, str] | None = None
    ) -> httpx.Response:
        request = self.http.build_request(
            method,
            f"https://updown.io/api/{path}",
            data=body,
            headers={"X-API-KEY": self.settings.updown_api_key.get_secret_value()},
        )
        return await call(PLATFORM.name, self.http, request)


def connect(http: httpx.AsyncClient) -> Monitor:
    return Updown(http, Settings.read())
