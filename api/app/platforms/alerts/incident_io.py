"""incident.io, through an HTTP alert source."""

from dataclasses import dataclass

import httpx
from pydantic import SecretStr

from app.platforms import Platform, PlatformSettings, call
from app.platforms.alerts import Alert, Alerter

PLATFORM = Platform(
    name="incident.io",
    kind="devops",
    docs="https://docs.incident.io/openapi/tags/alert-events-v2.json",
    tested="fake",
)


class Settings(PlatformSettings):
    incident_io_alert_source_id: str
    incident_io_token: SecretStr


@dataclass(frozen=True)
class IncidentIo:
    http: httpx.AsyncClient
    settings: Settings

    async def _send(self, event: dict[str, object]) -> None:
        source = self.settings.incident_io_alert_source_id
        token = self.settings.incident_io_token.get_secret_value()
        request = self.http.build_request(
            "POST",
            f"https://api.incident.io/v2/alert_events/http/{source}",
            json=event,
            headers={"Authorization": f"Bearer {token}"},
        )
        await call(PLATFORM.name, self.http, request)

    async def raise_alert(self, alert: Alert) -> None:
        await self._send(
            {
                "title": alert.title,
                "description": alert.text,
                "status": "firing",
                "deduplication_key": alert.key,
                "metadata": {"severity": alert.severity},
            }
        )

    async def resolve(self, key: str) -> None:
        await self._send({"title": "Resolved", "status": "resolved", "deduplication_key": key})


def connect(http: httpx.AsyncClient) -> Alerter:
    return IncidentIo(http, Settings.read())
