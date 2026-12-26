"""PagerDuty, through its Events API v2."""

from dataclasses import dataclass

import httpx
from pydantic import SecretStr

from app.platforms import Platform, PlatformSettings, call
from app.platforms.alerts import Alert, Alerter

PLATFORM = Platform(
    name="PagerDuty",
    kind="devops",
    docs="https://developer.pagerduty.com/docs/send-alert-event",
    tested="fake",
)


class Settings(PlatformSettings):
    pagerduty_routing_key: SecretStr


@dataclass(frozen=True)
class PagerDuty:
    http: httpx.AsyncClient
    settings: Settings

    async def _send(self, event: dict[str, object]) -> None:
        key = self.settings.pagerduty_routing_key.get_secret_value()
        request = self.http.build_request(
            "POST", "https://events.pagerduty.com/v2/enqueue", json={"routing_key": key, **event}
        )
        await call(PLATFORM.name, self.http, request)

    async def raise_alert(self, alert: Alert) -> None:
        payload = {
            "summary": alert.title,
            "source": "og-template",
            "severity": alert.severity,
            "custom_details": {"text": alert.text},
        }
        await self._send({"event_action": "trigger", "dedup_key": alert.key, "payload": payload})

    async def resolve(self, key: str) -> None:
        await self._send({"event_action": "resolve", "dedup_key": key})


def connect(http: httpx.AsyncClient) -> Alerter:
    return PagerDuty(http, Settings.read())
