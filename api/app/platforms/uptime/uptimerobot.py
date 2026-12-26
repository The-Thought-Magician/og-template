"""UptimeRobot, API version 2. The key goes in the body of a POST, never in an address."""

from dataclasses import dataclass

import httpx
from pydantic import SecretStr

from app.platforms import Platform, PlatformError, PlatformSettings, call, read_answer, read_text
from app.platforms.uptime import Check, Monitor, entries

PLATFORM = Platform(
    name="UptimeRobot",
    kind="devops",
    docs="https://uptimerobot.com/api/legacy/",
    tested="fake",
)


class Settings(PlatformSettings):
    uptimerobot_api_key: SecretStr


@dataclass(frozen=True)
class UptimeRobot:
    http: httpx.AsyncClient
    settings: Settings

    async def create(self, url: str, name: str) -> str:
        response = await self._post("newMonitor", {"type": "1", "url": url, "friendly_name": name})
        return read_text(PLATFORM.name, response, "monitor", "id")

    async def checks(self) -> list[Check]:
        response = await self._post("getMonitors", {})
        # 2 is up, 8 seems down, 9 is down. The others say neither.
        states = {2: True, 8: False, 9: False}
        return entries(
            PLATFORM.name,
            read_answer(PLATFORM.name, response, "monitors"),
            lambda e: Check(str(e["id"]), e["url"], e["friendly_name"], states.get(e["status"])),
        )

    async def remove(self, id: str) -> None:
        await self._post("deleteMonitor", {"id": id})

    async def _post(self, method: str, fields: dict[str, str]) -> httpx.Response:
        key = self.settings.uptimerobot_api_key.get_secret_value()
        url = f"https://api.uptimerobot.com/v2/{method}"
        body = {"api_key": key, "format": "json", **fields}
        request = self.http.build_request("POST", url, data=body)
        response = await call(PLATFORM.name, self.http, request)
        # A refusal comes with status 200.
        if read_answer(PLATFORM.name, response, "stat") != "ok":
            raise PlatformError(PLATFORM.name, response.status_code, "refused")
        return response


def connect(http: httpx.AsyncClient) -> Monitor:
    return UptimeRobot(http, Settings.read())
