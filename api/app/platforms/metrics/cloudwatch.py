"""Amazon CloudWatch custom metrics, through PutMetricData."""

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from urllib.parse import urlencode

import httpx
from pydantic import Field, SecretStr

from app.platforms import Platform, PlatformSettings, call
from app.platforms.aws import sign
from app.platforms.metrics import SERVICE, Meter, Point

PLATFORM = Platform(
    name="Amazon CloudWatch Metrics",
    kind="devops",
    docs="https://docs.aws.amazon.com/AmazonCloudWatch/latest/APIReference/API_PutMetricData.html",
    tested="fake",
)
# The most one request may hold.
MOST = 1000


class Settings(PlatformSettings):
    cloudwatch_metrics_region: str = Field(pattern=r"^[a-z0-9-]+$")
    cloudwatch_metrics_access_key_id: SecretStr
    cloudwatch_metrics_secret_access_key: SecretStr
    cloudwatch_metrics_session_token: SecretStr | None = None


def _fields(number: int, point: Point) -> dict[str, str]:
    start = f"MetricData.member.{number}."
    # CloudWatch adds values up itself, so a counter sends only what is new.
    fields = {
        f"{start}MetricName": point.name,
        f"{start}Value": str(point.change),
        f"{start}Timestamp": point.time.strftime("%Y-%m-%dT%H:%M:%SZ"),
    }
    for index, (name, value) in enumerate(point.labels.items(), 1):
        fields[f"{start}Dimensions.member.{index}.Name"] = name
        fields[f"{start}Dimensions.member.{index}.Value"] = value
    return fields


@dataclass(frozen=True)
class CloudWatch:
    http: httpx.AsyncClient
    settings: Settings

    async def send(self, points: Sequence[Point]) -> None:
        for first in range(0, len(points), MOST):
            await self._put(points[first : first + MOST])

    async def _put(self, points: Sequence[Point]) -> None:
        settings = self.settings
        form = {"Action": "PutMetricData", "Version": "2010-08-01", "Namespace": SERVICE}
        for number, point in enumerate(points, 1):
            form |= _fields(number, point)
        url = f"https://monitoring.{settings.cloudwatch_metrics_region}.amazonaws.com/"
        content = urlencode(form).encode()
        headers = {"Content-Type": "application/x-www-form-urlencoded"}
        session = settings.cloudwatch_metrics_session_token
        headers |= sign(
            "POST",
            httpx.URL(url),
            headers,
            content,
            access_key=settings.cloudwatch_metrics_access_key_id.get_secret_value(),
            secret_key=settings.cloudwatch_metrics_secret_access_key.get_secret_value(),
            region=settings.cloudwatch_metrics_region,
            service="monitoring",
            when=datetime.now(UTC),
            session_token=session.get_secret_value() if session else None,
        )
        request = self.http.build_request("POST", url, content=content, headers=headers)
        await call(PLATFORM.name, self.http, request)


def connect(http: httpx.AsyncClient) -> Meter:
    return CloudWatch(http, Settings.read())
