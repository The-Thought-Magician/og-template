"""SIGNL4, through its webhook. The address ends in the team's secret."""

from dataclasses import dataclass

import httpx
from pydantic import SecretStr

from app.platforms import Platform, PlatformSettings, call
from app.platforms.alerts import Alert, Alerter

PLATFORM = Platform(
    name="SIGNL4",
    kind="devops",
    docs="https://docs.signl4.com/integrations/webhook/",
    tested="fake",
)


class Settings(PlatformSettings):
    signl4_webhook_url: SecretStr


@dataclass(frozen=True)
class Signl4:
    http: httpx.AsyncClient
    settings: Settings

    async def _send(self, body: dict[str, str]) -> None:
        url = self.settings.signl4_webhook_url.get_secret_value()
        await call(PLATFORM.name, self.http, self.http.build_request("POST", url, json=body))

    async def raise_alert(self, alert: Alert) -> None:
        body = {"Title": alert.title, "Message": alert.text}
        await self._send(body | {"X-S4-ExternalID": alert.key, "X-S4-Status": "new"})

    async def resolve(self, key: str) -> None:
        await self._send({"X-S4-ExternalID": key, "X-S4-Status": "resolved"})


def connect(http: httpx.AsyncClient) -> Alerter:
    return Signl4(http, Settings.read())
