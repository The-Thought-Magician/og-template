"""Gitea, on your own server, with an access token."""

from dataclasses import dataclass
from urllib.parse import quote

import httpx
from pydantic import SecretStr

from app.platforms import Platform, PlatformSettings, ServerAddress, call, read_text
from app.platforms.repositories import Repository

PLATFORM = Platform(
    name="Gitea",
    kind="devops",
    docs="https://gitea.com/swagger.v1.json",
    tested="fake",
)


class Settings(PlatformSettings):
    gitea_url: ServerAddress
    # owner/name
    gitea_repository: str
    gitea_token: SecretStr


@dataclass(frozen=True)
class Gitea:
    http: httpx.AsyncClient
    settings: Settings

    async def latest_commit(self, branch: str) -> str:
        url = (
            f"{self.settings.gitea_url}/api/v1/repos/{self.settings.gitea_repository}"
            f"/branches/{quote(branch, safe='')}"
        )
        headers = {"Authorization": f"token {self.settings.gitea_token.get_secret_value()}"}
        request = self.http.build_request("GET", url, headers=headers)
        response = await call(PLATFORM.name, self.http, request)
        return read_text(PLATFORM.name, response, "commit", "id")


def connect(http: httpx.AsyncClient) -> Repository:
    return Gitea(http, Settings.read())
