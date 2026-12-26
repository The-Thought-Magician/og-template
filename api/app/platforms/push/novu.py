"""Novu. `to` is the subscriberId. The workflow decides the channels and uses the payload's
title, text and link. NOVU_URL is https://eu.api.novu.co for the EU region.

https://docs.novu.co/api-reference/events/trigger-event"""

from dataclasses import dataclass

import httpx
from pydantic import SecretStr, field_validator

from app.platforms import (
    Platform,
    PlatformError,
    PlatformSettings,
    call,
    read_answer,
    secure_address,
    short_code,
)
from app.platforms.push import Notification, Pusher

PLATFORM = Platform(
    name="Novu",
    kind="backend",
    docs="https://docs.novu.co/api-reference/events/trigger-event",
    tested="fake",
)


class Settings(PlatformSettings):
    novu_api_key: SecretStr
    novu_workflow_id: str
    novu_url: str = "https://api.novu.co"

    @field_validator("novu_url")
    @classmethod
    def secure(cls, value: str) -> str:
        return secure_address(value)


@dataclass(frozen=True)
class Novu:
    http: httpx.AsyncClient
    settings: Settings

    async def send(self, notification: Notification) -> None:
        request = self.http.build_request(
            "POST",
            f"{self.settings.novu_url}/v1/events/trigger",
            json={
                "name": self.settings.novu_workflow_id,
                "to": notification.to,
                "payload": {
                    "title": notification.title,
                    "text": notification.text,
                    "link": notification.link,
                },
            },
            headers={"Authorization": f"ApiKey {self.settings.novu_api_key.get_secret_value()}"},
        )
        response = await call(PLATFORM.name, self.http, request)
        if read_answer(PLATFORM.name, response, "acknowledged") is not True:
            code = short_code(response, ("status",))
            raise PlatformError(PLATFORM.name, response.status_code, code)


def connect(http: httpx.AsyncClient) -> Pusher:
    return Novu(http, Settings.read())
