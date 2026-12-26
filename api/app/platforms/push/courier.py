"""Courier, to the user's push channel. `to` is the user_id. The link is in the message's data.

https://www.courier.com/docs/reference/send/message"""

from dataclasses import dataclass

import httpx
from pydantic import SecretStr

from app.platforms import Platform, PlatformSettings, call, read_answer
from app.platforms.push import Notification, Pusher

PLATFORM = Platform(
    name="Courier",
    kind="backend",
    docs="https://www.courier.com/docs/reference/send/message",
    tested="fake",
)


class Settings(PlatformSettings):
    courier_api_key: SecretStr


@dataclass(frozen=True)
class Courier:
    http: httpx.AsyncClient
    settings: Settings

    async def send(self, notification: Notification) -> None:
        request = self.http.build_request(
            "POST",
            "https://api.courier.com/send",
            json={
                "message": {
                    "to": {"user_id": notification.to},
                    "content": {"title": notification.title, "body": notification.text},
                    "data": {"link": notification.link},
                    "routing": {"method": "single", "channels": ["push"]},
                }
            },
            headers={"Authorization": f"Bearer {self.settings.courier_api_key.get_secret_value()}"},
        )
        response = await call(PLATFORM.name, self.http, request)
        read_answer(PLATFORM.name, response, "requestId")


def connect(http: httpx.AsyncClient) -> Pusher:
    return Courier(http, Settings.read())
