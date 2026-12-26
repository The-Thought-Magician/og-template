"""Pushover. `to` is the user or group key.

https://pushover.net/api"""

from dataclasses import dataclass

import httpx
from pydantic import SecretStr

from app.platforms import Platform, PlatformError, PlatformSettings, call, read_answer
from app.platforms.push import Notification, Pusher

PLATFORM = Platform(
    name="Pushover",
    kind="backend",
    docs="https://pushover.net/api",
    tested="fake",
)


class Settings(PlatformSettings):
    pushover_api_token: SecretStr


@dataclass(frozen=True)
class Pushover:
    http: httpx.AsyncClient
    settings: Settings

    async def send(self, notification: Notification) -> None:
        request = self.http.build_request(
            "POST",
            "https://api.pushover.net/1/messages.json",
            json={
                "token": self.settings.pushover_api_token.get_secret_value(),
                "user": notification.to,
                "title": notification.title,
                "message": notification.text,
                "url": notification.link,
            },
        )
        response = await call(PLATFORM.name, self.http, request)
        if read_answer(PLATFORM.name, response, "status") != 1:
            raise PlatformError(PLATFORM.name, response.status_code)


def connect(http: httpx.AsyncClient) -> Pusher:
    return Pushover(http, Settings.read())
