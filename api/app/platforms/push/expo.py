"""Expo push. `to` is an ExponentPushToken. The link arrives as data.url for the app to open.

https://docs.expo.dev/push-notifications/sending-notifications/"""

from dataclasses import dataclass

import httpx
from pydantic import SecretStr

from app.platforms import Platform, PlatformError, PlatformSettings, call, read_answer, short_code
from app.platforms.push import Notification, Pusher

PLATFORM = Platform(
    name="Expo",
    kind="backend",
    docs="https://docs.expo.dev/push-notifications/sending-notifications/",
    tested="fake",
)


class Settings(PlatformSettings):
    # Only needed when the project has turned on enhanced push security.
    expo_access_token: SecretStr | None = None


@dataclass(frozen=True)
class Expo:
    http: httpx.AsyncClient
    settings: Settings

    async def send(self, notification: Notification) -> None:
        headers = {}
        if self.settings.expo_access_token:
            token = self.settings.expo_access_token.get_secret_value()
            headers["Authorization"] = f"Bearer {token}"
        request = self.http.build_request(
            "POST",
            "https://exp.host/--/api/v2/push/send",
            json={
                "to": [notification.to],
                "title": notification.title,
                "body": notification.text,
                "data": {"url": notification.link},
            },
            headers=headers,
        )
        response = await call(PLATFORM.name, self.http, request)
        if read_answer(PLATFORM.name, response, "data", 0, "status") != "ok":
            code = short_code(response, ("data", "0", "details", "error"))
            raise PlatformError(PLATFORM.name, response.status_code, code)


def connect(http: httpx.AsyncClient) -> Pusher:
    return Expo(http, Settings.read())
