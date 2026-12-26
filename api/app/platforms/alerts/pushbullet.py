"""A Pushbullet note to your own devices."""

from dataclasses import dataclass

import httpx
from pydantic import SecretStr

from app.platforms import Platform, PlatformSettings, call
from app.platforms.alerts import Alert, Alerter

PLATFORM = Platform(
    name="Pushbullet",
    kind="devops",
    docs="https://docs.pushbullet.com/",
    tested="fake",
)


class Settings(PlatformSettings):
    pushbullet_access_token: SecretStr


@dataclass(frozen=True)
class Pushbullet:
    http: httpx.AsyncClient
    settings: Settings

    async def raise_alert(self, alert: Alert) -> None:
        token = self.settings.pushbullet_access_token.get_secret_value()
        request = self.http.build_request(
            "POST",
            "https://api.pushbullet.com/v2/pushes",
            json={"type": "note", "title": alert.title, "body": alert.text},
            headers={"Access-Token": token},
        )
        await call(PLATFORM.name, self.http, request)


def connect(http: httpx.AsyncClient) -> Alerter:
    return Pushbullet(http, Settings.read())
