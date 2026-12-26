"""Cloudflare Queues with an HTTP pull consumer. A pull answers at once, without waiting.

https://developers.cloudflare.com/queues/configuration/pull-consumers/
https://developers.cloudflare.com/api/resources/queues/subresources/messages/methods/push/
https://developers.cloudflare.com/api/resources/queues/subresources/messages/methods/bulk_push/
https://developers.cloudflare.com/api/resources/queues/subresources/messages/methods/ack/
"""

from dataclasses import dataclass
from itertools import batched

import httpx
from pydantic import SecretStr

from app.platforms import Platform, PlatformError, PlatformSettings, call, read_answer
from app.platforms.queue import Queue, Received

PLATFORM = Platform(
    name="Cloudflare Queues",
    kind="backend",
    docs="https://developers.cloudflare.com/queues/configuration/pull-consumers/",
    tested="fake",
)


class Settings(PlatformSettings):
    cloudflare_account_id: str
    cloudflare_queue_id: str
    cloudflare_api_token: SecretStr


@dataclass(frozen=True)
class Cloudflare:
    http: httpx.AsyncClient
    settings: Settings

    async def _call(self, path: str, values: dict[str, object]) -> httpx.Response:
        settings = self.settings
        request = self.http.build_request(
            "POST",
            f"https://api.cloudflare.com/client/v4/accounts/{settings.cloudflare_account_id}"
            f"/queues/{settings.cloudflare_queue_id}/messages{path}",
            json=values,
            headers={"Authorization": f"Bearer {settings.cloudflare_api_token.get_secret_value()}"},
        )
        response = await call(PLATFORM.name, self.http, request)
        if read_answer(PLATFORM.name, response, "success") is not True:
            raise PlatformError(PLATFORM.name, response.status_code, "not_successful")
        return response

    async def send(self, body: str) -> None:
        # Only a text message reaches a pull consumer as it was sent.
        await self._call("", {"body": body, "content_type": "text"})

    async def send_many(self, bodies: list[str]) -> None:
        for group in batched(bodies, 100, strict=False):
            messages = [{"body": body, "content_type": "text"} for body in group]
            await self._call("/batch", {"messages": messages})

    async def receive(self, count: int, *, wait: int, hold: int) -> list[Received]:
        response = await self._call(
            "/pull", {"batch_size": min(count, 100), "visibility_timeout_ms": hold * 1000}
        )
        try:
            return [
                Received(found["body"], found["lease_id"], int(found["attempts"]))
                for found in response.json()["result"]["messages"]
            ]
        except (ValueError, LookupError, TypeError):
            raise PlatformError(PLATFORM.name, response.status_code, "unexpected_answer") from None

    async def finish(self, message: Received) -> None:
        await self._call("/ack", {"acks": [{"lease_id": message.receipt}], "retries": []})

    async def retry_later(self, message: Received, seconds: int) -> None:
        retry = {"lease_id": message.receipt, "delay_seconds": min(seconds, 43200)}
        await self._call("/ack", {"acks": [], "retries": [retry]})


def connect(http: httpx.AsyncClient) -> Queue:
    return Cloudflare(http, Settings.read())
