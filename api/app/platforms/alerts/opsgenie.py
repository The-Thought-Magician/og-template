"""Opsgenie alerts. The alert's key is Opsgenie's alias. US accounts only."""

from dataclasses import dataclass
from urllib.parse import quote

import httpx
from pydantic import SecretStr

from app.platforms import Platform, PlatformSettings, call
from app.platforms.alerts import Alert, Alerter, Severity

PLATFORM = Platform(
    name="Opsgenie",
    kind="devops",
    docs="https://docs.opsgenie.com/docs/alert-api",
    tested="fake",
)

PRIORITIES: dict[Severity, str] = {"critical": "P1", "error": "P2", "warning": "P3", "info": "P5"}


class Settings(PlatformSettings):
    opsgenie_api_key: SecretStr


@dataclass(frozen=True)
class Opsgenie:
    http: httpx.AsyncClient
    settings: Settings

    async def _send(self, path: str, body: object) -> None:
        key = self.settings.opsgenie_api_key.get_secret_value()
        request = self.http.build_request(
            "POST",
            f"https://api.opsgenie.com/v2/alerts{path}",
            json=body,
            headers={"Authorization": f"GenieKey {key}"},
        )
        await call(PLATFORM.name, self.http, request)

    async def raise_alert(self, alert: Alert) -> None:
        body = {
            # Opsgenie's limit for the message.
            "message": alert.title[:130],
            "alias": alert.key,
            "description": alert.text,
            "priority": PRIORITIES[alert.severity],
        }
        await self._send("", body)

    async def resolve(self, key: str) -> None:
        await self._send(f"/{quote(key, safe='')}/close?identifierType=alias", {})


def connect(http: httpx.AsyncClient) -> Alerter:
    return Opsgenie(http, Settings.read())
