"""DigitalOcean Container Registry."""

from dataclasses import dataclass
from urllib.parse import quote

import httpx
from pydantic import SecretStr

from app.platforms import Platform, PlatformSettings, call, read_answer
from app.platforms.registries import Registry, names

PLATFORM = Platform(
    name="DigitalOcean Container Registry",
    kind="devops",
    docs="https://docs.digitalocean.com/reference/api/digitalocean/",
    tested="fake",
)


class Settings(PlatformSettings):
    digitalocean_registry: str
    digitalocean_registry_token: SecretStr


@dataclass(frozen=True)
class DigitalOceanRegistry:
    http: httpx.AsyncClient
    settings: Settings

    async def tags(self, repository: str) -> list[str]:
        registry = quote(self.settings.digitalocean_registry, safe="")
        url = (
            f"https://api.digitalocean.com/v2/registries/{registry}"
            f"/repositories/{quote(repository, safe='')}/tags?per_page=100"
        )
        token = self.settings.digitalocean_registry_token.get_secret_value()
        headers = {"Authorization": f"Bearer {token}"}
        request = self.http.build_request("GET", url, headers=headers)
        response = await call(PLATFORM.name, self.http, request)
        return names(PLATFORM.name, read_answer(PLATFORM.name, response, "tags"), "tag")


def connect(http: httpx.AsyncClient) -> Registry:
    return DigitalOceanRegistry(http, Settings.read())
