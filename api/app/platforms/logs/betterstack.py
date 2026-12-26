"""Better Stack Logs, through a source's HTTP address."""

from collections.abc import Sequence
from dataclasses import dataclass

import httpx
from pydantic import SecretStr

from app.platforms import Platform, PlatformSettings, call
from app.platforms.logs import Line, Shipper

PLATFORM = Platform(
    name="Better Stack",
    kind="devops",
    docs="https://betterstack.com/docs/logs/ingesting-data/http/logs/",
    tested="fake",
)


class Settings(PlatformSettings):
    betterstack_ingesting_host: str
    betterstack_source_token: SecretStr


@dataclass(frozen=True)
class BetterStack:
    http: httpx.AsyncClient
    settings: Settings

    async def send(self, lines: Sequence[Line]) -> None:
        token = self.settings.betterstack_source_token.get_secret_value()
        request = self.http.build_request(
            "POST",
            f"https://{self.settings.betterstack_ingesting_host}",
            json=[{"dt": line.time.isoformat(), **line.document} for line in lines],
            headers={"Authorization": f"Bearer {token}"},
        )
        await call(PLATFORM.name, self.http, request)


def connect(http: httpx.AsyncClient) -> Shipper:
    return BetterStack(http, Settings.read())
