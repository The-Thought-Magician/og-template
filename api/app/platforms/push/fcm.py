"""Firebase Cloud Messaging with a service account. `to` is a registration token.

https://firebase.google.com/docs/reference/fcm/rest/v1/projects.messages/send
https://firebase.google.com/docs/reference/fcm/rest/v1/projects.messages
"""

from dataclasses import dataclass
from datetime import UTC, datetime

import httpx

from app.platforms import Platform, call, gcp, read_answer
from app.platforms.push import Notification, Pusher
from app.platforms.tokens import Tokens

PLATFORM = Platform(
    name="Firebase Cloud Messaging",
    kind="backend",
    docs="https://firebase.google.com/docs/reference/fcm/rest/v1/projects.messages/send",
    tested="fake",
)
SCOPE = "https://www.googleapis.com/auth/firebase.messaging"


class Settings(gcp.Settings):
    fcm_project_id: str


@dataclass(frozen=True)
class Fcm:
    http: httpx.AsyncClient
    settings: Settings
    tokens: Tokens

    async def send(self, notification: Notification) -> None:
        token = await self.tokens.get(datetime.now(UTC))
        request = self.http.build_request(
            "POST",
            f"https://fcm.googleapis.com/v1/projects/{self.settings.fcm_project_id}/messages:send",
            json={
                "message": {
                    "token": notification.to,
                    "notification": {"title": notification.title, "body": notification.text},
                    "data": {"link": notification.link},
                    "webpush": {"fcm_options": {"link": notification.link}},
                }
            },
            headers={"Authorization": f"Bearer {token}"},
        )
        response = await call(PLATFORM.name, self.http, request)
        read_answer(PLATFORM.name, response, "name")


def connect(http: httpx.AsyncClient) -> Pusher:
    settings = Settings.read()
    return Fcm(http, settings, gcp.tokens(http, settings, SCOPE))
