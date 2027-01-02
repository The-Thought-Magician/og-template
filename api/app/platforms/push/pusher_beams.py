"""Pusher Beams, sent to one interest with the publish API and the instance's secret key.

Sources: https://pusher.com/docs/beams/reference/publish-api/ (POST
/publish_api/v1/instances/{instanceId}/publishes/interests, Bearer secret key, JSON body)
and https://pusher.com/docs/beams/reference/publish-payloads (the web format: notification
with title, body and deep_link).
"""

from dataclasses import dataclass

import httpx
from pydantic import SecretStr

from app.platforms import Platform, PlatformSettings, call
from app.platforms.push import Notification, Pusher

PLATFORM = Platform(
    name="Pusher Beams",
    kind="backend",
    docs="https://pusher.com/docs/beams/reference/publish-api/",
    tested="fake",
)


class Settings(PlatformSettings):
    pusher_beams_instance_id: str
    pusher_beams_secret_key: SecretStr


@dataclass(frozen=True)
class Beams:
    http: httpx.AsyncClient
    settings: Settings

    async def send(self, notification: Notification) -> None:
        instance = self.settings.pusher_beams_instance_id
        request = self.http.build_request(
            "POST",
            f"https://{instance}.pushnotifications.pusher.com/publish_api/v1/instances/"
            f"{instance}/publishes/interests",
            json={
                "interests": [notification.to],
                "web": {
                    "notification": {
                        "title": notification.title,
                        "body": notification.text,
                        "deep_link": notification.link,
                    }
                },
            },
            headers={
                "Authorization": "Bearer "
                + self.settings.pusher_beams_secret_key.get_secret_value()
            },
        )
        await call(PLATFORM.name, self.http, request)


def connect(http: httpx.AsyncClient) -> Pusher:
    return Beams(http, Settings.read())
