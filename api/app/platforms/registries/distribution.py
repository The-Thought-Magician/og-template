"""The open source Docker registry (CNCF Distribution), with no sign-in or a basic one."""

from dataclasses import dataclass
from urllib.parse import quote

import httpx
from pydantic import SecretStr

from app.platforms import Platform, PlatformSettings, ServerAddress, basic, call, read_answer
from app.platforms.registries import Registry, names

PLATFORM = Platform(
    name="CNCF Distribution",
    kind="devops",
    docs="https://github.com/distribution/distribution/blob/main/docs/content/spec/api.md",
    tested="fake",
)


class Settings(PlatformSettings):
    distribution_url: ServerAddress
    distribution_username: str | None = None
    distribution_password: SecretStr | None = None


@dataclass(frozen=True)
class Distribution:
    http: httpx.AsyncClient
    settings: Settings

    async def tags(self, repository: str) -> list[str]:
        url = f"{self.settings.distribution_url}/v2/{quote(repository)}/tags/list?n=100"
        user, password = self.settings.distribution_username, self.settings.distribution_password
        headers = {}
        if user and password:
            headers = {"Authorization": basic(user, password.get_secret_value())}
        request = self.http.build_request("GET", url, headers=headers)
        response = await call(PLATFORM.name, self.http, request)
        return names(PLATFORM.name, read_answer(PLATFORM.name, response, "tags"), "")


def connect(http: httpx.AsyncClient) -> Registry:
    return Distribution(http, Settings.read())
