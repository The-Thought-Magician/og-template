"""Prometheus Pushgateway, which Prometheus then reads. Each process pushes its own group."""

from collections.abc import Sequence
from dataclasses import dataclass
from urllib.parse import quote

import httpx

from app.platforms import Platform, PlatformSettings, ServerAddress, call
from app.platforms.metrics import SERVICE, Meter, Point, exposition

PLATFORM = Platform(
    name="Prometheus Pushgateway",
    kind="devops",
    docs="https://github.com/prometheus/pushgateway",
    tested="fake",
)


class Settings(PlatformSettings):
    pushgateway_url: ServerAddress


@dataclass(frozen=True)
class Pushgateway:
    http: httpx.AsyncClient
    settings: Settings

    async def send(self, points: Sequence[Point]) -> None:
        instance = points[0].labels.get("instance", "one") if points else "one"
        url = (
            f"{self.settings.pushgateway_url}/metrics/job/{SERVICE}"
            f"/instance/{quote(instance, safe='')}"
        )
        # The gateway refuses a time of its own on a line.
        content = exposition(points, timed=False)
        request = self.http.build_request("POST", url, content=content)
        await call(PLATFORM.name, self.http, request)


def connect(http: httpx.AsyncClient) -> Meter:
    return Pushgateway(http, Settings.read())
