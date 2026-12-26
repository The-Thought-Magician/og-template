"""Splunk's HTTP Event Collector. A batch is one event object after another in one request."""

import json
from collections.abc import Sequence
from dataclasses import dataclass

import httpx
from pydantic import SecretStr

from app.platforms import Platform, PlatformSettings, call
from app.platforms.logs import SERVICE, Line, Shipper

PLATFORM = Platform(
    name="Splunk",
    kind="devops",
    docs="https://help.splunk.com/en/splunk-enterprise/get-started/get-data-in/9.4/get-data-with-http-event-collector/format-events-for-http-event-collector",
    tested="fake",
)


class Settings(PlatformSettings):
    splunk_hec_url: str
    splunk_hec_token: SecretStr


@dataclass(frozen=True)
class Splunk:
    http: httpx.AsyncClient
    settings: Settings

    async def send(self, lines: Sequence[Line]) -> None:
        events = "".join(
            json.dumps(
                {
                    "time": line.time.timestamp(),
                    "source": SERVICE,
                    "sourcetype": "_json",
                    "event": line.document,
                }
            )
            for line in lines
        )
        token = self.settings.splunk_hec_token.get_secret_value()
        request = self.http.build_request(
            "POST",
            f"{self.settings.splunk_hec_url.rstrip('/')}/services/collector/event",
            content=events,
            headers={"Authorization": f"Splunk {token}", "Content-Type": "application/json"},
        )
        await call(PLATFORM.name, self.http, request)


def connect(http: httpx.AsyncClient) -> Shipper:
    return Splunk(http, Settings.read())
