"""OpenTSDB, through /api/put."""

import re
from collections.abc import Sequence
from dataclasses import dataclass

import httpx

from app.platforms import Platform, PlatformSettings, ServerAddress, call
from app.platforms.metrics import Meter, Point, milliseconds

PLATFORM = Platform(
    name="OpenTSDB",
    kind="devops",
    docs="http://opentsdb.net/docs/build/html/api_http/put.html",
    tested="fake",
)


class Settings(PlatformSettings):
    opentsdb_url: ServerAddress


def _plain(value: str) -> str:
    """A tag may hold only these characters, so a route such as /a/{id} is rewritten."""
    return re.sub(r"[^A-Za-z0-9._/-]", "_", value) or "none"


@dataclass(frozen=True)
class OpenTsdb:
    http: httpx.AsyncClient
    settings: Settings

    async def send(self, points: Sequence[Point]) -> None:
        body = [
            {
                "metric": point.name,
                "timestamp": milliseconds(point.time),
                "value": point.value,
                "tags": {name: _plain(value) for name, value in point.labels.items()},
            }
            for point in points
        ]
        url = f"{self.settings.opentsdb_url}/api/put"
        request = self.http.build_request("POST", url, json=body)
        await call(PLATFORM.name, self.http, request)


def connect(http: httpx.AsyncClient) -> Meter:
    return OpenTsdb(http, Settings.read())
