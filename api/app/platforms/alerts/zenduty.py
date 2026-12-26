"""Zenduty, through its API integration."""

from dataclasses import dataclass

import httpx
from pydantic import SecretStr

from app.platforms import Platform, PlatformSettings, call
from app.platforms.alerts import Alert, Alerter

PLATFORM = Platform(
    name="Zenduty",
    kind="devops",
    docs="https://zenduty.com/docs/api-integration/",
    tested="fake",
)


class Settings(PlatformSettings):
    zenduty_integration_key: SecretStr


@dataclass(frozen=True)
class Zenduty:
    http: httpx.AsyncClient
    settings: Settings

    async def _send(self, kind: str, title: str, text: str, key: str) -> None:
        integration = self.settings.zenduty_integration_key.get_secret_value()
        request = self.http.build_request(
            "POST",
            f"https://events.zenduty.com/api/events/{integration}/",
            json={"alert_type": kind, "message": title, "summary": text, "entity_id": key},
        )
        await call(PLATFORM.name, self.http, request)

    async def raise_alert(self, alert: Alert) -> None:
        # Zenduty's alert types include our four severity names.
        await self._send(alert.severity, alert.title, alert.text, alert.key)

    async def resolve(self, key: str) -> None:
        await self._send("resolved", "Resolved", "Resolved", key)


def connect(http: httpx.AsyncClient) -> Alerter:
    return Zenduty(http, Settings.read())
