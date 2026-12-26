"""Loggly's HTTP bulk address: one event per line. The token is part of the address."""

import json
from collections.abc import Sequence
from dataclasses import dataclass

import httpx
from pydantic import SecretStr

from app.platforms import Platform, PlatformSettings, call
from app.platforms.logs import Line, Shipper

PLATFORM = Platform(
    name="Loggly",
    kind="devops",
    docs="https://documentation.solarwinds.com/en/success_center/loggly/content/admin/http-bulk-endpoint.htm",
    tested="fake",
)


class Settings(PlatformSettings):
    loggly_token: SecretStr


@dataclass(frozen=True)
class Loggly:
    http: httpx.AsyncClient
    settings: Settings

    async def send(self, lines: Sequence[Line]) -> None:
        events = "".join(
            json.dumps({"timestamp": line.time.isoformat(), **line.document}) + "\n"
            for line in lines
        )
        token = self.settings.loggly_token.get_secret_value()
        request = self.http.build_request(
            "POST",
            f"https://logs-01.loggly.com/bulk/{token}/tag/bulk/",
            content=events,
            headers={"Content-Type": "text/plain"},
        )
        await call(PLATFORM.name, self.http, request)


def connect(http: httpx.AsyncClient) -> Shipper:
    return Loggly(http, Settings.read())
