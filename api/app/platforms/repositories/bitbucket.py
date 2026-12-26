"""Bitbucket Cloud, with an access token of the repository."""

from dataclasses import dataclass
from urllib.parse import quote

import httpx
from pydantic import SecretStr

from app.platforms import Platform, PlatformSettings, call, read_text
from app.platforms.repositories import Repository

PLATFORM = Platform(
    name="Bitbucket",
    kind="devops",
    docs="https://api.bitbucket.org/swagger.json",
    tested="fake",
)


class Settings(PlatformSettings):
    bitbucket_token: SecretStr
    bitbucket_workspace: str
    bitbucket_repository: str


@dataclass(frozen=True)
class Bitbucket:
    http: httpx.AsyncClient
    settings: Settings

    async def latest_commit(self, branch: str) -> str:
        url = (
            "https://api.bitbucket.org/2.0/repositories"
            f"/{self.settings.bitbucket_workspace}/{self.settings.bitbucket_repository}"
            f"/refs/branches/{quote(branch, safe='')}"
        )
        headers = {"Authorization": f"Bearer {self.settings.bitbucket_token.get_secret_value()}"}
        request = self.http.build_request("GET", url, headers=headers)
        response = await call(PLATFORM.name, self.http, request)
        return read_text(PLATFORM.name, response, "target", "hash")


def connect(http: httpx.AsyncClient) -> Repository:
    return Bitbucket(http, Settings.read())
