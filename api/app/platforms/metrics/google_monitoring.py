"""Google Cloud Monitoring custom metrics, through timeSeries.create."""

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from urllib.parse import quote

import httpx

from app.platforms import Platform, call, gcp
from app.platforms.metrics import Meter, Point
from app.platforms.tokens import Tokens

PLATFORM = Platform(
    name="Google Cloud Monitoring",
    kind="devops",
    docs="https://monitoring.googleapis.com/$discovery/rest?version=v3",
    tested="fake",
)
SCOPE = "https://www.googleapis.com/auth/monitoring.write"
# The most time series one request may hold.
MOST = 200


class Settings(gcp.Settings):
    google_monitoring_project: str


def _time(time: datetime) -> str:
    return time.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


def _series(point: Point, project: str) -> dict[str, object]:
    interval = {"endTime": _time(point.time)}
    if point.kind == "counter":
        interval["startTime"] = _time(point.started)
    return {
        "metric": {"type": f"custom.googleapis.com/{point.name}", "labels": point.labels},
        "resource": {"type": "global", "labels": {"project_id": project}},
        "metricKind": "GAUGE" if point.kind == "gauge" else "CUMULATIVE",
        "valueType": "DOUBLE",
        "points": [{"interval": interval, "value": {"doubleValue": point.value}}],
    }


@dataclass(frozen=True)
class GoogleMonitoring:
    http: httpx.AsyncClient
    settings: Settings
    tokens: Tokens

    async def send(self, points: Sequence[Point]) -> None:
        project = self.settings.google_monitoring_project
        url = f"https://monitoring.googleapis.com/v3/projects/{quote(project, safe='')}/timeSeries"
        for first in range(0, len(points), MOST):
            series = [_series(point, project) for point in points[first : first + MOST]]
            token = await self.tokens.get(datetime.now(UTC))
            headers = {"Authorization": f"Bearer {token}"}
            body = {"timeSeries": series}
            request = self.http.build_request("POST", url, json=body, headers=headers)
            await call(PLATFORM.name, self.http, request)


def connect(http: httpx.AsyncClient) -> Meter:
    settings = Settings.read()
    return GoogleMonitoring(http, settings, gcp.tokens(http, settings, SCOPE))
