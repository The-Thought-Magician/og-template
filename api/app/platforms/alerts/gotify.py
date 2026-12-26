"""A Gotify server."""

from dataclasses import dataclass

import httpx
from pydantic import SecretStr

from app.platforms import Platform, PlatformSettings, call
from app.platforms.alerts import Alert, Alerter, Severity

PLATFORM = Platform(
    name="Gotify",
    kind="devops",
    docs="https://gotify.net/docs/pushmsg",
    tested="fake",
)

PRIORITIES: dict[Severity, int] = {"critical": 10, "error": 8, "warning": 5, "info": 2}


class Settings(PlatformSettings):
    gotify_url: str
    gotify_app_token: SecretStr


@dataclass(frozen=True)
class Gotify:
    http: httpx.AsyncClient
    settings: Settings

    async def raise_alert(self, alert: Alert) -> None:
        request = self.http.build_request(
            "POST",
            f"{self.settings.gotify_url.rstrip('/')}/message",
            data={
                "title": alert.title,
                "message": alert.text,
                "priority": PRIORITIES[alert.severity],
            },
            headers={"X-Gotify-Key": self.settings.gotify_app_token.get_secret_value()},
        )
        await call(PLATFORM.name, self.http, request)


def connect(http: httpx.AsyncClient) -> Alerter:
    return Gotify(http, Settings.read())
