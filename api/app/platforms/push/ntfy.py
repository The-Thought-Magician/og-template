"""ntfy, published as JSON. `to` is the topic: on a server without access control, whoever
knows it can read it. NTFY_URL is your own server, or https://ntfy.sh.

https://docs.ntfy.sh/publish/"""

from dataclasses import dataclass

import httpx
from pydantic import SecretStr, field_validator

from app.platforms import (
    Platform,
    PlatformSettings,
    call,
    read_answer,
    secure_address,
)
from app.platforms.push import Notification, Pusher

PLATFORM = Platform(
    name="ntfy",
    kind="backend",
    docs="https://docs.ntfy.sh/publish/",
    tested="fake",
)


class Settings(PlatformSettings):
    ntfy_url: str = "https://ntfy.sh"
    ntfy_token: SecretStr | None = None

    @field_validator("ntfy_url")
    @classmethod
    def secure(cls, value: str) -> str:
        return secure_address(value)


@dataclass(frozen=True)
class Ntfy:
    http: httpx.AsyncClient
    settings: Settings

    async def send(self, notification: Notification) -> None:
        headers = {}
        if self.settings.ntfy_token:
            headers["Authorization"] = f"Bearer {self.settings.ntfy_token.get_secret_value()}"
        request = self.http.build_request(
            "POST",
            f"{self.settings.ntfy_url}/",
            json={
                "topic": notification.to,
                "title": notification.title,
                "message": notification.text,
                "click": notification.link,
            },
            headers=headers,
        )
        response = await call(PLATFORM.name, self.http, request)
        read_answer(PLATFORM.name, response, "id")


def connect(http: httpx.AsyncClient) -> Pusher:
    return Ntfy(http, Settings.read())
