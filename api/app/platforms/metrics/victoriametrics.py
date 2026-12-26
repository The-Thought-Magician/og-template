"""VictoriaMetrics, our own metrics server: one small program. See docs/operations.md."""

from collections.abc import Sequence
from dataclasses import dataclass

import httpx

from app.platforms import Platform, PlatformSettings, ServerAddress, call
from app.platforms.metrics import Meter, Point, exposition

PLATFORM = Platform(
    name="VictoriaMetrics",
    kind="devops",
    docs="https://docs.victoriametrics.com/victoriametrics/url-examples/",
    tested="fake",
)


class Settings(PlatformSettings):
    victoriametrics_url: ServerAddress = "http://localhost:8428"


@dataclass(frozen=True)
class VictoriaMetrics:
    http: httpx.AsyncClient
    settings: Settings

    async def send(self, points: Sequence[Point]) -> None:
        url = f"{self.settings.victoriametrics_url}/api/v1/import/prometheus"
        content = exposition(points, timed=True)
        request = self.http.build_request("POST", url, content=content)
        await call(PLATFORM.name, self.http, request)


def connect(http: httpx.AsyncClient) -> Meter:
    return VictoriaMetrics(http, Settings.read())
