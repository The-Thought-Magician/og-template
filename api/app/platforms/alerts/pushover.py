"""Pushover notifications."""

from dataclasses import dataclass

import httpx
from pydantic import SecretStr

from app.platforms import Platform, PlatformSettings, call
from app.platforms.alerts import Alert, Alerter, Severity

PLATFORM = Platform(
    name="Pushover",
    kind="devops",
    docs="https://pushover.net/api",
    tested="fake",
)

PRIORITIES: dict[Severity, int] = {"critical": 1, "error": 0, "warning": 0, "info": -1}


class Settings(PlatformSettings):
    pushover_app_token: SecretStr
    pushover_user_key: SecretStr


@dataclass(frozen=True)
class Pushover:
    http: httpx.AsyncClient
    settings: Settings

    async def raise_alert(self, alert: Alert) -> None:
        request = self.http.build_request(
            "POST",
            "https://api.pushover.net/1/messages.json",
            data={
                "token": self.settings.pushover_app_token.get_secret_value(),
                "user": self.settings.pushover_user_key.get_secret_value(),
                # Pushover's limits.
                "title": alert.title[:250],
                "message": alert.text[:1024],
                "priority": PRIORITIES[alert.severity],
            },
        )
        await call(PLATFORM.name, self.http, request)


def connect(http: httpx.AsyncClient) -> Alerter:
    return Pushover(http, Settings.read())
