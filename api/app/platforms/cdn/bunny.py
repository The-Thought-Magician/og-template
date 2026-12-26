"""bunny.net: purging one address at a time."""

from collections.abc import Sequence
from dataclasses import dataclass

import httpx
from pydantic import SecretStr

from app.platforms import Platform, PlatformSettings, call
from app.platforms.cdn import Purger

PLATFORM = Platform(
    name="bunny.net",
    kind="devops",
    docs="https://docs.bunny.net/reference/purgepublic_indexpost",
    tested="fake",
)


class Settings(PlatformSettings):
    bunny_api_key: SecretStr


@dataclass(frozen=True)
class Bunny:
    http: httpx.AsyncClient
    settings: Settings

    async def purge(self, urls: Sequence[str]) -> None:
        headers = {"AccessKey": self.settings.bunny_api_key.get_secret_value()}
        for one in urls:
            request = self.http.build_request(
                "POST", "https://api.bunny.net/purge", params={"url": one}, headers=headers
            )
            await call(PLATFORM.name, self.http, request)


def connect(http: httpx.AsyncClient) -> Purger:
    return Bunny(http, Settings.read())
