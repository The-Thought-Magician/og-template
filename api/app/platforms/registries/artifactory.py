"""JFrog Artifactory: the tags of an image in one Docker repository of it."""

from dataclasses import dataclass
from urllib.parse import quote

import httpx
from pydantic import SecretStr

from app.platforms import Platform, PlatformSettings, ServerAddress, call, read_answer
from app.platforms.registries import Registry, names

PLATFORM = Platform(
    name="JFrog Artifactory",
    kind="devops",
    docs="https://jfrog.com/help/r/jfrog-rest-apis/list-docker-tags",
    tested="fake",
)


class Settings(PlatformSettings):
    # Such as https://myserver.jfrog.io
    artifactory_url: ServerAddress
    artifactory_repository: str
    artifactory_token: SecretStr


@dataclass(frozen=True)
class Artifactory:
    http: httpx.AsyncClient
    settings: Settings

    async def tags(self, repository: str) -> list[str]:
        key = quote(self.settings.artifactory_repository, safe="")
        url = (
            f"{self.settings.artifactory_url}/artifactory/api/docker/{key}"
            f"/v2/{quote(repository)}/tags/list?n=100"
        )
        token = self.settings.artifactory_token.get_secret_value()
        headers = {"Authorization": f"Bearer {token}"}
        request = self.http.build_request("GET", url, headers=headers)
        response = await call(PLATFORM.name, self.http, request)
        return names(PLATFORM.name, read_answer(PLATFORM.name, response, "tags"), "")


def connect(http: httpx.AsyncClient) -> Registry:
    return Artifactory(http, Settings.read())
