"""ilert, through its Events API."""

from dataclasses import dataclass

import httpx
from pydantic import SecretStr

from app.platforms import Platform, PlatformSettings, call
from app.platforms.alerts import Alert, Alerter

PLATFORM = Platform(
    name="ilert",
    kind="devops",
    docs="https://api.ilert.com/api-docs/",
    tested="fake",
)


class Settings(PlatformSettings):
    ilert_integration_key: SecretStr


@dataclass(frozen=True)
class Ilert:
    http: httpx.AsyncClient
    settings: Settings

    async def _send(self, event_type: str, key: str, fields: dict[str, str]) -> None:
        integration = self.settings.ilert_integration_key.get_secret_value()
        event = {"integrationKey": integration, "eventType": event_type, "alertKey": key}
        request = self.http.build_request(
            "POST", "https://api.ilert.com/api/events", json=event | fields
        )
        await call(PLATFORM.name, self.http, request)

    async def raise_alert(self, alert: Alert) -> None:
        await self._send("ALERT", alert.key, {"summary": alert.title, "details": alert.text})

    async def resolve(self, key: str) -> None:
        # ilert requires a summary on every event.
        await self._send("RESOLVE", key, {"summary": "Resolved"})


def connect(http: httpx.AsyncClient) -> Alerter:
    return Ilert(http, Settings.read())
