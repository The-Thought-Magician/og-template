"""Gerrit, with a user name and an HTTP token."""

from dataclasses import dataclass
from urllib.parse import quote

import httpx
from pydantic import SecretStr

from app.platforms import Platform, PlatformSettings, ServerAddress, basic, call, read_text
from app.platforms.repositories import Repository

PLATFORM = Platform(
    name="Gerrit",
    kind="devops",
    docs="https://gerrit-review.googlesource.com/Documentation/rest-api-projects.html",
    tested="fake",
)


class Settings(PlatformSettings):
    gerrit_url: ServerAddress
    gerrit_project: str
    gerrit_username: str
    gerrit_token: SecretStr


@dataclass(frozen=True)
class Gerrit:
    http: httpx.AsyncClient
    settings: Settings

    async def latest_commit(self, branch: str) -> str:
        url = (
            f"{self.settings.gerrit_url}/a/projects/{quote(self.settings.gerrit_project, safe='')}"
            f"/branches/{quote(branch, safe='')}"
        )
        token = self.settings.gerrit_token.get_secret_value()
        headers = {"Authorization": basic(self.settings.gerrit_username, token)}
        request = self.http.build_request("GET", url, headers=headers)
        response = await call(PLATFORM.name, self.http, request)
        # Gerrit puts this before its JSON so that a page cannot run it.
        content = response.content.removeprefix(b")]}'")
        clean = httpx.Response(response.status_code, content=content)
        return read_text(PLATFORM.name, clean, "revision")


def connect(http: httpx.AsyncClient) -> Repository:
    return Gerrit(http, Settings.read())
