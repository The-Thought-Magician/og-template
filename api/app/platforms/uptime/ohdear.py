"""Oh Dear: HTTP monitors of one team."""

from dataclasses import dataclass
from urllib.parse import quote

import httpx
from pydantic import SecretStr

from app.platforms import Platform, PlatformSettings, call, read_answer, read_text
from app.platforms.uptime import Check, Monitor, entries

PLATFORM = Platform(
    name="Oh Dear",
    kind="devops",
    docs="https://ohdear.app/docs/api/monitors",
    tested="fake",
)


class Settings(PlatformSettings):
    ohdear_api_token: SecretStr
    ohdear_team_id: int


@dataclass(frozen=True)
class OhDear:
    http: httpx.AsyncClient
    settings: Settings

    async def create(self, url: str, name: str) -> str:
        team = self.settings.ohdear_team_id
        monitor = {"team_id": team, "type": "http", "url": url, "friendly_name": name}
        response = await self._send("POST", "monitors", monitor)
        return read_text(PLATFORM.name, response, "id")

    async def checks(self) -> list[Check]:
        response = await self._send("GET", "monitors")
        states = {"succeeded": True, "failed": False}
        return entries(
            PLATFORM.name,
            read_answer(PLATFORM.name, response, "data"),
            lambda e: Check(
                str(e["id"]),
                e["url"],
                e.get("friendly_name") or "",
                states.get(e.get("summarized_check_result")),
            ),
        )

    async def remove(self, id: str) -> None:
        await self._send("DELETE", f"monitors/{quote(id, safe='')}")

    async def _send(self, method: str, path: str, body: object = None) -> httpx.Response:
        request = self.http.build_request(
            method,
            f"https://ohdear.app/api/{path}",
            json=body,
            headers={
                "Authorization": f"Bearer {self.settings.ohdear_api_token.get_secret_value()}"
            },
        )
        return await call(PLATFORM.name, self.http, request)


def connect(http: httpx.AsyncClient) -> Monitor:
    return OhDear(http, Settings.read())
