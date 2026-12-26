"""Our own log server: VictoriaLogs in Docker (deploy/logs), through its JSON stream address."""

import json
from collections.abc import Sequence
from dataclasses import dataclass

import httpx

from app.platforms import Platform, PlatformSettings, call
from app.platforms.logs import Line, Shipper

PLATFORM = Platform(
    name="VictoriaLogs",
    kind="devops",
    docs="https://docs.victoriametrics.com/victorialogs/data-ingestion/#json-stream-api",
    tested="live",
)


class Settings(PlatformSettings):
    victorialogs_url: str = "http://127.0.0.1:9428"


@dataclass(frozen=True)
class VictoriaLogs:
    http: httpx.AsyncClient
    settings: Settings

    async def send(self, lines: Sequence[Line]) -> None:
        body = "".join(
            json.dumps({"time": line.time.isoformat(), **line.document}) + "\n" for line in lines
        )
        request = self.http.build_request(
            "POST",
            f"{self.settings.victorialogs_url.rstrip('/')}/insert/jsonline",
            params={"_stream_fields": "service", "_time_field": "time", "_msg_field": "message"},
            content=body,
            headers={"Content-Type": "application/stream+json"},
        )
        await call(PLATFORM.name, self.http, request)


def connect(http: httpx.AsyncClient) -> Shipper:
    return VictoriaLogs(http, Settings.read())
