"""Fastly: purging one address at a time."""

from collections.abc import Sequence
from dataclasses import dataclass

import httpx
from pydantic import SecretStr

from app.platforms import Platform, PlatformSettings, call
from app.platforms.cdn import Purger

PLATFORM = Platform(
    name="Fastly",
    kind="devops",
    docs="https://github.com/fastly/fastly-go/blob/main/docs/PurgeAPI.md",
    tested="fake",
)


class Settings(PlatformSettings):
    fastly_api_token: SecretStr


@dataclass(frozen=True)
class Fastly:
    http: httpx.AsyncClient
    settings: Settings

    async def purge(self, urls: Sequence[str]) -> None:
        headers = {"Fastly-Key": self.settings.fastly_api_token.get_secret_value()}
        for one in urls:
            # Fastly names a cached object by its address without the scheme.
            cached = one.partition("://")[2]
            url = f"https://api.fastly.com/purge/{cached}"
            request = self.http.build_request("POST", url, headers=headers)
            await call(PLATFORM.name, self.http, request)


def connect(http: httpx.AsyncClient) -> Purger:
    return Fastly(http, Settings.read())
