"""Cloudflare: removing single files of one zone, at most 100 in one call."""

from collections.abc import Sequence
from dataclasses import dataclass

import httpx
from pydantic import SecretStr

from app.platforms import Platform, PlatformError, PlatformSettings, call, read_answer
from app.platforms.cdn import Purger

PLATFORM = Platform(
    name="Cloudflare CDN",
    kind="devops",
    docs="https://developers.cloudflare.com/api/resources/cache/methods/purge/",
    tested="fake",
)


class Settings(PlatformSettings):
    cloudflare_cache_token: SecretStr
    cloudflare_cache_zone: str


@dataclass(frozen=True)
class Cloudflare:
    http: httpx.AsyncClient
    settings: Settings

    async def purge(self, urls: Sequence[str]) -> None:
        url = (
            "https://api.cloudflare.com/client/v4/zones/"
            f"{self.settings.cloudflare_cache_zone}/purge_cache"
        )
        token = self.settings.cloudflare_cache_token.get_secret_value()
        headers = {"Authorization": f"Bearer {token}"}
        for first in range(0, len(urls), 100):
            body = {"files": list(urls[first : first + 100])}
            request = self.http.build_request("POST", url, json=body, headers=headers)
            response = await call(PLATFORM.name, self.http, request)
            if read_answer(PLATFORM.name, response, "success") is not True:
                raise PlatformError(PLATFORM.name, response.status_code, "refused")


def connect(http: httpx.AsyncClient) -> Purger:
    return Cloudflare(http, Settings.read())
