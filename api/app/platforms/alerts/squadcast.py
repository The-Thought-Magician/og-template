"""Squadcast, now SolarWinds Incident Response, through its Incident Webhook."""

from dataclasses import dataclass

import httpx
from pydantic import SecretStr

from app.platforms import Platform, PlatformSettings, call
from app.platforms.alerts import Alert, Alerter

PLATFORM = Platform(
    name="Squadcast",
    kind="devops",
    docs="https://support.incidents.cloud.solarwinds.com/integrations/incident-webhook-incident-webhook-api",
    tested="fake",
)


class Settings(PlatformSettings):
    squadcast_webhook_url: SecretStr


@dataclass(frozen=True)
class Squadcast:
    http: httpx.AsyncClient
    settings: Settings

    async def _send(self, body: dict[str, str]) -> None:
        url = self.settings.squadcast_webhook_url.get_secret_value()
        await call(PLATFORM.name, self.http, self.http.build_request("POST", url, json=body))

    async def raise_alert(self, alert: Alert) -> None:
        body = {"message": alert.title, "description": alert.text}
        await self._send(body | {"status": "trigger", "event_id": alert.key})

    async def resolve(self, key: str) -> None:
        await self._send({"status": "resolve", "event_id": key})


def connect(http: httpx.AsyncClient) -> Alerter:
    return Squadcast(http, Settings.read())
