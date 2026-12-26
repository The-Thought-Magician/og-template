"""DigitalOcean's CDN for Spaces: purging file paths of one endpoint."""

from collections.abc import Sequence
from dataclasses import dataclass
from urllib.parse import quote

import httpx
from pydantic import SecretStr

from app.platforms import Platform, PlatformSettings, call
from app.platforms.cdn import Purger, path_of

PLATFORM = Platform(
    name="DigitalOcean CDN",
    kind="devops",
    docs="https://docs.digitalocean.com/reference/api/digitalocean/",
    tested="fake",
)


class Settings(PlatformSettings):
    digitalocean_cdn_token: SecretStr
    digitalocean_cdn_id: str


@dataclass(frozen=True)
class DigitalOceanCdn:
    http: httpx.AsyncClient
    settings: Settings

    async def purge(self, urls: Sequence[str]) -> None:
        url = (
            "https://api.digitalocean.com/v2/cdn/endpoints/"
            f"{quote(self.settings.digitalocean_cdn_id, safe='')}/cache"
        )
        token = self.settings.digitalocean_cdn_token.get_secret_value()
        # File paths are written without the first slash.
        body = {"files": [path_of(one).removeprefix("/") for one in urls]}
        headers = {"Authorization": f"Bearer {token}"}
        request = self.http.build_request("DELETE", url, json=body, headers=headers)
        await call(PLATFORM.name, self.http, request)


def connect(http: httpx.AsyncClient) -> Purger:
    return DigitalOceanCdn(http, Settings.read())
