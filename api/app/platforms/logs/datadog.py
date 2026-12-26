"""Datadog's HTTP log intake."""

from collections.abc import Sequence
from dataclasses import dataclass

import httpx
from pydantic import SecretStr

from app.platforms import Platform, PlatformSettings, call
from app.platforms.logs import Line, Shipper

PLATFORM = Platform(
    name="Datadog",
    kind="devops",
    docs="https://docs.datadoghq.com/api/latest/logs/send-logs/",
    tested="fake",
)


class Settings(PlatformSettings):
    datadog_api_key: SecretStr
    datadog_site: str = "datadoghq.com"


@dataclass(frozen=True)
class Datadog:
    http: httpx.AsyncClient
    settings: Settings

    async def send(self, lines: Sequence[Line]) -> None:
        entries = []
        for line in lines:
            document = line.document
            level = document.pop("level")
            entries.append(
                {"ddsource": "python", "status": level, "date": line.time.isoformat(), **document}
            )
        request = self.http.build_request(
            "POST",
            f"https://http-intake.logs.{self.settings.datadog_site}/api/v2/logs",
            json=entries,
            headers={"DD-API-KEY": self.settings.datadog_api_key.get_secret_value()},
        )
        await call(PLATFORM.name, self.http, request)


def connect(http: httpx.AsyncClient) -> Shipper:
    return Datadog(http, Settings.read())
