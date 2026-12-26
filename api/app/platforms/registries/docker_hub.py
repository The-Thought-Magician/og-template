"""Docker Hub: an access token is made from a user name and a personal access token, then used."""

from dataclasses import dataclass
from urllib.parse import quote

import httpx
from pydantic import SecretStr

from app.platforms import Platform, PlatformSettings, call, read_answer, read_text
from app.platforms.registries import Registry, names

PLATFORM = Platform(
    name="Docker Hub",
    kind="devops",
    docs="https://docs.docker.com/reference/api/hub/latest/",
    tested="fake",
)


class Settings(PlatformSettings):
    # Your user or organization name, and a token of it.
    docker_hub_username: str
    docker_hub_token: SecretStr


@dataclass(frozen=True)
class DockerHub:
    http: httpx.AsyncClient
    settings: Settings

    async def tags(self, repository: str) -> list[str]:
        token = self.settings.docker_hub_token.get_secret_value()
        login = {"identifier": self.settings.docker_hub_username, "secret": token}
        answer = await self._send("POST", "auth/token", login)
        access = read_text(PLATFORM.name, answer, "access_token")
        namespace, _, name = repository.rpartition("/")
        path = (
            f"namespaces/{quote(namespace or 'library', safe='')}"
            f"/repositories/{quote(name, safe='')}/tags?page_size=100"
        )
        response = await self._send("GET", path, access=access)
        return names(PLATFORM.name, read_answer(PLATFORM.name, response, "results"), "name")

    async def _send(
        self, method: str, path: str, body: object = None, access: str = ""
    ) -> httpx.Response:
        headers = {"Authorization": f"Bearer {access}"} if access else {}
        url = f"https://hub.docker.com/v2/{path}"
        request = self.http.build_request(method, url, json=body, headers=headers)
        return await call(PLATFORM.name, self.http, request)


def connect(http: httpx.AsyncClient) -> Registry:
    return DockerHub(http, Settings.read())
