"""OneSignal. `to` is the user's external_id.

https://documentation.onesignal.com/reference/push-notification"""

from dataclasses import dataclass

import httpx
from pydantic import SecretStr

from app.platforms import Platform, PlatformError, PlatformSettings, call, read_answer
from app.platforms.push import Notification, Pusher

PLATFORM = Platform(
    name="OneSignal",
    kind="backend",
    docs="https://documentation.onesignal.com/reference/push-notification",
    tested="fake",
)


class Settings(PlatformSettings):
    onesignal_app_id: str
    onesignal_api_key: SecretStr


@dataclass(frozen=True)
class Onesignal:
    http: httpx.AsyncClient
    settings: Settings

    async def send(self, notification: Notification) -> None:
        request = self.http.build_request(
            "POST",
            "https://api.onesignal.com/notifications",
            json={
                "app_id": self.settings.onesignal_app_id,
                "include_aliases": {"external_id": [notification.to]},
                "target_channel": "push",
                "headings": {"en": notification.title},
                "contents": {"en": notification.text},
                "url": notification.link,
            },
            headers={"Authorization": f"Key {self.settings.onesignal_api_key.get_secret_value()}"},
        )
        response = await call(PLATFORM.name, self.http, request)
        # A 200 answer with no id means that nothing was sent.
        if not read_answer(PLATFORM.name, response, "id"):
            raise PlatformError(PLATFORM.name, response.status_code)


def connect(http: httpx.AsyncClient) -> Pusher:
    return Onesignal(http, Settings.read())
