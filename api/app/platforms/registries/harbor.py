"""Harbor, with a robot account or a user. A repository is written project/name."""

from dataclasses import dataclass
from urllib.parse import quote

import httpx
from pydantic import SecretStr

from app.platforms import (
    Platform,
    PlatformError,
    PlatformSettings,
    ServerAddress,
    basic,
    call,
    read_answer,
)
from app.platforms.registries import Registry, names

PLATFORM = Platform(
    name="Harbor",
    kind="devops",
    docs="https://github.com/goharbor/harbor/blob/main/api/v2.0/swagger.yaml",
    tested="fake",
)


class Settings(PlatformSettings):
    harbor_url: ServerAddress
    harbor_username: str
    harbor_password: SecretStr


@dataclass(frozen=True)
class Harbor:
    http: httpx.AsyncClient
    settings: Settings

    async def tags(self, repository: str) -> list[str]:
        project, _, name = repository.partition("/")
        # Harbor asks for a slash in the name to be encoded twice.
        name = quote(quote(name, safe=""), safe="")
        url = (
            f"{self.settings.harbor_url}/api/v2.0/projects/{quote(project, safe='')}"
            f"/repositories/{name}/artifacts?with_tag=true&page_size=100"
        )
        password = self.settings.harbor_password.get_secret_value()
        headers = {"Authorization": basic(self.settings.harbor_username, password)}
        request = self.http.build_request("GET", url, headers=headers)
        response = await call(PLATFORM.name, self.http, request)
        artifacts = read_answer(PLATFORM.name, response)
        if not isinstance(artifacts, list):
            raise PlatformError(PLATFORM.name, response.status_code, "unexpected_answer")
        found: list[str] = []
        for number in range(len(artifacts)):
            listed = read_answer(PLATFORM.name, response, number, "tags")
            # An artifact with no tag has null.
            found += names(PLATFORM.name, listed or [], "name")
        return found


def connect(http: httpx.AsyncClient) -> Registry:
    return Harbor(http, Settings.read())
