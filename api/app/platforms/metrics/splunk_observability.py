"""Splunk Observability Cloud, through its data point API."""

from collections.abc import Sequence
from dataclasses import dataclass

import httpx
from pydantic import Field, SecretStr

from app.platforms import Platform, PlatformSettings, call
from app.platforms.metrics import Meter, Point, milliseconds

PLATFORM = Platform(
    name="Splunk Observability Cloud",
    kind="devops",
    docs="https://dev.splunk.com/observability/reference/api/ingest_data/latest",
    tested="fake",
)


class Settings(PlatformSettings):
    # Such as us0. It becomes part of the address.
    splunk_observability_realm: str = Field(pattern=r"^[a-z0-9]+$")
    splunk_observability_token: SecretStr


@dataclass(frozen=True)
class SplunkObservability:
    http: httpx.AsyncClient
    settings: Settings

    async def send(self, points: Sequence[Point]) -> None:
        body: dict[str, list[object]] = {}
        for point in points:
            array = "gauge" if point.kind == "gauge" else "cumulative_counter"
            body.setdefault(array, []).append(
                {
                    "metric": point.name,
                    "value": point.value,
                    "dimensions": point.labels,
                    "timestamp": milliseconds(point.time),
                }
            )
        realm = self.settings.splunk_observability_realm
        token = self.settings.splunk_observability_token.get_secret_value()
        request = self.http.build_request(
            "POST",
            f"https://ingest.{realm}.observability.splunkcloud.com/v2/datapoint",
            json=body,
            headers={"X-SF-Token": token},
        )
        await call(PLATFORM.name, self.http, request)


def connect(http: httpx.AsyncClient) -> Meter:
    return SplunkObservability(http, Settings.read())
