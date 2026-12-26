"""SuprSend. `to` is the distinct_id. The workflow decides the channels and uses the data's
title, text and link.

https://docs.suprsend.com/reference/trigger-workflow-api"""

from dataclasses import dataclass

import httpx
from pydantic import SecretStr

from app.platforms import Platform, PlatformError, PlatformSettings, call, read_answer
from app.platforms.push import Notification, Pusher

PLATFORM = Platform(
    name="SuprSend",
    kind="backend",
    docs="https://docs.suprsend.com/reference/trigger-workflow-api",
    tested="fake",
)


class Settings(PlatformSettings):
    suprsend_api_key: SecretStr
    suprsend_workflow: str


@dataclass(frozen=True)
class Suprsend:
    http: httpx.AsyncClient
    settings: Settings

    async def send(self, notification: Notification) -> None:
        request = self.http.build_request(
            "POST",
            "https://hub.suprsend.com/trigger/",
            json={
                "workflow": self.settings.suprsend_workflow,
                "recipients": [{"distinct_id": notification.to}],
                "data": {
                    "title": notification.title,
                    "text": notification.text,
                    "link": notification.link,
                },
            },
            headers={
                "Authorization": f"Bearer {self.settings.suprsend_api_key.get_secret_value()}"
            },
        )
        response = await call(PLATFORM.name, self.http, request)
        # 207 means that some of what was asked for failed.
        if response.status_code == 207:
            raise PlatformError(PLATFORM.name, response.status_code)
        read_answer(PLATFORM.name, response, "message_id")


def connect(http: httpx.AsyncClient) -> Pusher:
    return Suprsend(http, Settings.read())
