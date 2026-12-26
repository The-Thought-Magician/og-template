"""InfluxDB version 2, with its line protocol."""

from collections.abc import Sequence
from dataclasses import dataclass

import httpx
from pydantic import SecretStr

from app.platforms import Platform, PlatformSettings, ServerAddress, call
from app.platforms.metrics import Meter, Point, milliseconds

PLATFORM = Platform(
    name="InfluxDB",
    kind="devops",
    docs="https://docs.influxdata.com/influxdb/v2/write-data/developer-tools/api/",
    tested="fake",
)


class Settings(PlatformSettings):
    influxdb_url: ServerAddress
    influxdb_org: str
    influxdb_bucket: str
    influxdb_token: SecretStr


def _escaped(value: str) -> str:
    for special in ("\\", ",", "=", " "):
        value = value.replace(special, "\\" + special)
    return value


def _line(point: Point) -> str:
    tags = "".join(f",{name}={_escaped(value)}" for name, value in point.labels.items())
    return f"{point.name}{tags} value={point.value} {milliseconds(point.time)}\n"


@dataclass(frozen=True)
class InfluxDb:
    http: httpx.AsyncClient
    settings: Settings

    async def send(self, points: Sequence[Point]) -> None:
        settings = self.settings
        request = self.http.build_request(
            "POST",
            f"{settings.influxdb_url}/api/v2/write",
            params={
                "org": settings.influxdb_org,
                "bucket": settings.influxdb_bucket,
                "precision": "ms",
            },
            content="".join(_line(point) for point in points),
            headers={"Authorization": f"Token {settings.influxdb_token.get_secret_value()}"},
        )
        await call(PLATFORM.name, self.http, request)


def connect(http: httpx.AsyncClient) -> Meter:
    return InfluxDb(http, Settings.read())
