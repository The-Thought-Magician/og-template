"""Google Cloud Pub/Sub: publish to a topic, pull from its subscription.

`attempts` is 0 unless the subscription has a dead letter policy. One hide is at most 10 minutes.

https://docs.cloud.google.com/pubsub/docs/reference/rest/v1/projects.topics/publish
https://docs.cloud.google.com/pubsub/docs/reference/rest/v1/projects.subscriptions/pull
https://docs.cloud.google.com/pubsub/docs/reference/rest/v1/projects.subscriptions/modifyAckDeadline
"""

import base64
from dataclasses import dataclass
from datetime import UTC, datetime
from itertools import batched

import httpx

from app.platforms import Platform, PlatformError, call, gcp, read_answer
from app.platforms.queue import Queue, Received
from app.platforms.tokens import Tokens

PLATFORM = Platform(
    name="Google Cloud Pub/Sub",
    kind="backend",
    docs="https://docs.cloud.google.com/pubsub/docs/reference/rest/v1/projects.subscriptions/pull",
    tested="fake",
)
SCOPE = "https://www.googleapis.com/auth/pubsub"


class Settings(gcp.Settings):
    pubsub_topic: str
    pubsub_subscription: str


@dataclass(frozen=True)
class PubSub:
    http: httpx.AsyncClient
    settings: Settings
    tokens: Tokens

    async def _call(self, target: str, values: dict[str, object]) -> httpx.Response:
        token = await self.tokens.get(datetime.now(UTC))
        request = self.http.build_request(
            "POST",
            f"https://pubsub.googleapis.com/v1/{target}",
            json=values,
            headers={"Authorization": f"Bearer {token}"},
            # A pull may wait at the server before it answers.
            timeout=60,
        )
        return await call(PLATFORM.name, self.http, request)

    async def _publish(self, bodies: list[str]) -> None:
        messages = [{"data": base64.b64encode(body.encode()).decode()} for body in bodies]
        response = await self._call(f"{self.settings.pubsub_topic}:publish", {"messages": messages})
        read_answer(PLATFORM.name, response, "messageIds")

    async def send(self, body: str) -> None:
        await self._publish([body])

    async def send_many(self, bodies: list[str]) -> None:
        for group in batched(bodies, 1000, strict=False):
            await self._publish(list(group))

    async def receive(self, count: int, *, wait: int, hold: int) -> list[Received]:
        """Pub/Sub chooses how long to wait, so `wait` is not sent."""
        response = await self._call(
            f"{self.settings.pubsub_subscription}:pull", {"maxMessages": count}
        )
        try:
            taken = [
                Received(
                    base64.b64decode(found["message"].get("data", "")).decode(),
                    found["ackId"],
                    int(found.get("deliveryAttempt", 0)),
                )
                for found in response.json().get("receivedMessages", [])
            ]
        except (ValueError, LookupError, TypeError, AttributeError):
            raise PlatformError(PLATFORM.name, response.status_code, "unexpected_answer") from None
        if taken:
            await self._hide([message.receipt for message in taken], hold)
        return taken

    async def _hide(self, receipts: list[str], seconds: int) -> None:
        await self._call(
            f"{self.settings.pubsub_subscription}:modifyAckDeadline",
            {"ackIds": receipts, "ackDeadlineSeconds": min(seconds, 600)},
        )

    async def finish(self, message: Received) -> None:
        await self._call(
            f"{self.settings.pubsub_subscription}:acknowledge", {"ackIds": [message.receipt]}
        )

    async def retry_later(self, message: Received, seconds: int) -> None:
        await self._hide([message.receipt], seconds)


def connect(http: httpx.AsyncClient) -> Queue:
    settings = Settings.read()
    return PubSub(http, settings, gcp.tokens(http, settings, SCOPE))
