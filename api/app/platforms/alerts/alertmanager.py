"""Prometheus Alertmanager, through its v2 API.

The key alone is the alert's identity, so a resolve finds it. An alert that is not raised again
ends by itself after an hour.
"""

from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

import httpx

from app.platforms import Platform, PlatformSettings, call
from app.platforms.alerts import Alert, Alerter

PLATFORM = Platform(
    name="Prometheus Alertmanager",
    kind="devops",
    docs="https://prometheus.io/docs/alerting/latest/alerts_api/",
    tested="fake",
)


class Settings(PlatformSettings):
    alertmanager_url: str


@dataclass(frozen=True)
class Alertmanager:
    http: httpx.AsyncClient
    settings: Settings

    async def _send(self, alert: dict[str, object]) -> None:
        url = f"{self.settings.alertmanager_url.rstrip('/')}/api/v2/alerts"
        await call(PLATFORM.name, self.http, self.http.build_request("POST", url, json=[alert]))

    async def raise_alert(self, alert: Alert) -> None:
        annotations = {
            "summary": alert.title,
            "description": alert.text,
            "severity": alert.severity,
        }
        ends = datetime.now(UTC) + timedelta(hours=1)
        await self._send(
            {"labels": _labels(alert.key), "annotations": annotations, "endsAt": ends.isoformat()}
        )

    async def resolve(self, key: str) -> None:
        await self._send({"labels": _labels(key), "endsAt": datetime.now(UTC).isoformat()})


def _labels(key: str) -> dict[str, str]:
    return {"alertname": key, "service": "og-template"}


def connect(http: httpx.AsyncClient) -> Alerter:
    return Alertmanager(http, Settings.read())
