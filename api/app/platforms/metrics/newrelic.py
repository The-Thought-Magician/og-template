"""New Relic metrics, through the Metric API. A counter is sent as a count, a gauge as a gauge."""

from collections.abc import Sequence
from dataclasses import dataclass

import httpx
from pydantic import SecretStr

from app.platforms import Platform, PlatformSettings, ServerAddress, call
from app.platforms.metrics import Meter, Point, milliseconds

PLATFORM = Platform(
    name="New Relic metrics",
    kind="devops",
    docs=(
        "https://docs.newrelic.com/docs/data-apis/ingest-apis/metric-api/report-metrics-metric-api/"
    ),
    tested="fake",
)
# The docs' metric types: "count" for a counter, "gauge" for a gauge.
TYPES = {"counter": "count", "gauge": "gauge"}


class Settings(PlatformSettings):
    newrelic_license_key: SecretStr
    # The data centre's own address, such as https://metric-api.eu.newrelic.com for the EU.
    newrelic_url: ServerAddress = "https://metric-api.newrelic.com"


def _metric(point: Point) -> dict[str, object]:
    # A counter is sent as its increase since the last batch, which is what a count means.
    value = point.change if point.kind == "counter" else point.value
    return {
        "name": point.name,
        "type": TYPES[point.kind],
        "value": value,
        "timestamp": milliseconds(point.time),
        "attributes": dict(point.labels),
    }


@dataclass(frozen=True)
class NewRelic:
    http: httpx.AsyncClient
    settings: Settings

    async def send(self, points: Sequence[Point]) -> None:
        key = self.settings.newrelic_license_key.get_secret_value()
        # One batch holds every point, as the Metric API takes a list of these objects.
        body = [{"metrics": [_metric(point) for point in points]}]
        url = f"{self.settings.newrelic_url}/metric/v1"
        request = self.http.build_request(
            "POST", url, json=body, headers={"Api-Key": key, "Content-Type": "application/json"}
        )
        await call(PLATFORM.name, self.http, request)


def connect(http: httpx.AsyncClient) -> Meter:
    return NewRelic(http, Settings.read())
