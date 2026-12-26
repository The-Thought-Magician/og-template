"""Forgejo, on your own server, with an access token."""

from dataclasses import dataclass
from urllib.parse import quote

import httpx
from pydantic import SecretStr

from app.platforms import Platform, PlatformSettings, ServerAddress, call, read_text
from app.platforms.repositories import Repository

PLATFORM = Platform(
    name="Forgejo",
    kind="devops",
    docs="https://codeberg.org/swagger.v1.json",
    tested="fake",
)


class Settings(PlatformSettings):
    forgejo_url: ServerAddress
    # owner/name
    forgejo_repository: str
    forgejo_token: SecretStr


@dataclass(frozen=True)
class Forgejo:
    http: httpx.AsyncClient
    settings: Settings

    async def latest_commit(self, branch: str) -> str:
        url = (
            f"{self.settings.forgejo_url}/api/v1/repos/{self.settings.forgejo_repository}"
            f"/branches/{quote(branch, safe='')}"
        )
        headers = {"Authorization": f"token {self.settings.forgejo_token.get_secret_value()}"}
        request = self.http.build_request("GET", url, headers=headers)
        response = await call(PLATFORM.name, self.http, request)
        return read_text(PLATFORM.name, response, "commit", "id")


def connect(http: httpx.AsyncClient) -> Repository:
    return Forgejo(http, Settings.read())
