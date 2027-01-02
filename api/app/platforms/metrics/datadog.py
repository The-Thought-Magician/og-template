"""Datadog metrics, through the metrics API v2. A counter is sent as a count, a gauge as a gauge."""

import re
from collections.abc import Sequence
from dataclasses import dataclass

import httpx
from pydantic import SecretStr

from app.platforms import Platform, PlatformSettings, ServerAddress, call
from app.platforms.metrics import Meter, Point

PLATFORM = Platform(
    name="Datadog metrics",
    kind="devops",
    docs="https://docs.datadoghq.com/api/latest/metrics/submit-metrics.md",
    tested="fake",
)
# The docs' metric types: 1 is a count and 3 a gauge.
TYPES = {"counter": 1, "gauge": 3}


class Settings(PlatformSettings):
    datadog_api_key: SecretStr
    # The site's own address, such as https://api.datadoghq.eu for the EU.
    datadog_url: ServerAddress = "https://api.datadoghq.com"


NAME_OUTSIDE = re.compile(r"[^A-Za-z0-9._/-]")
VALUE_OUTSIDE = re.compile(r"[^A-Za-z0-9._/:-]")


def _tag(name: str, value: str) -> str:
    """A tag is name:value. Characters outside the usual set, such as braces, become _ in both."""
    # A colon is allowed in a value only: in a name it would split the tag in two.
    clean_name = NAME_OUTSIDE.sub("_", name) or "none"
    clean_value = VALUE_OUTSIDE.sub("_", value) or "none"
    return f"{clean_name}:{clean_value}"


def _series(point: Point) -> dict[str, object]:
    # A counter is sent as its increase since the last batch, which is what a count means.
    value = point.change if point.kind == "counter" else point.value
    return {
        "metric": point.name,
        "type": TYPES[point.kind],
        "points": [{"timestamp": int(point.time.timestamp()), "value": value}],
        "tags": [_tag(label, text) for label, text in point.labels.items()],
    }


@dataclass(frozen=True)
class Datadog:
    http: httpx.AsyncClient
    settings: Settings

    async def send(self, points: Sequence[Point]) -> None:
        key = self.settings.datadog_api_key.get_secret_value()
        body = {"series": [_series(point) for point in points]}
        url = f"{self.settings.datadog_url}/api/v2/series"
        request = self.http.build_request("POST", url, json=body, headers={"DD-API-KEY": key})
        await call(PLATFORM.name, self.http, request)


def connect(http: httpx.AsyncClient) -> Meter:
    return Datadog(http, Settings.read())
