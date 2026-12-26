"""Azure Service Bus queues, through its REST API with a shared access key.

A queue's lock duration (5 minutes at most) is how long a received message is hidden, so set
it on the queue. The REST API cannot delay a retry, so a message comes back when its lock ends.

https://learn.microsoft.com/en-us/rest/api/servicebus/send-message-to-queue
https://learn.microsoft.com/en-us/rest/api/servicebus/send-message-batch
https://learn.microsoft.com/en-us/rest/api/servicebus/peek-lock-message-non-destructive-read
https://learn.microsoft.com/en-us/rest/api/servicebus/delete-message
https://learn.microsoft.com/en-us/rest/api/servicebus/unlock-message
https://learn.microsoft.com/en-us/rest/api/eventhub/generate-sas-token
"""

import base64
import hashlib
import hmac
import json
import time
from dataclasses import dataclass
from urllib.parse import quote

import httpx
from pydantic import SecretStr

from app.platforms import Platform, PlatformError, PlatformSettings, call
from app.platforms.queue import Queue, Received

PLATFORM = Platform(
    name="Azure Service Bus",
    kind="backend",
    docs="https://learn.microsoft.com/en-us/rest/api/servicebus/peek-lock-message-non-destructive-read",
    tested="fake",
)


class Settings(PlatformSettings):
    servicebus_namespace: str
    servicebus_queue: str
    servicebus_key_name: str
    servicebus_key: SecretStr


@dataclass(frozen=True)
class ServiceBus:
    http: httpx.AsyncClient
    settings: Settings

    def _token(self, resource: str) -> str:
        address = quote(resource, safe="")
        expires = int(time.time()) + 3600
        key = self.settings.servicebus_key.get_secret_value().encode()
        digest = hmac.new(key, f"{address}\n{expires}".encode(), hashlib.sha256).digest()
        signature = quote(base64.b64encode(digest), safe="")
        return (
            f"SharedAccessSignature sr={address}&sig={signature}&se={expires}"
            f"&skn={self.settings.servicebus_key_name}"
        )

    async def _call(
        self, method: str, path: str, content: str = "", content_type: str | None = None
    ) -> httpx.Response:
        settings = self.settings
        base = f"https://{settings.servicebus_namespace}.servicebus.windows.net"
        queue = f"{base}/{settings.servicebus_queue}"
        headers = {"Authorization": self._token(queue)}
        if content_type:
            headers["Content-Type"] = content_type
        request = self.http.build_request(
            method, f"{queue}/messages{path}", content=content, headers=headers, timeout=75
        )
        return await call(PLATFORM.name, self.http, request)

    async def send(self, body: str) -> None:
        await self._call("POST", "", body, "text/plain; charset=utf-8")

    async def send_many(self, bodies: list[str]) -> None:
        batch = json.dumps([{"Body": body} for body in bodies])
        # With a charset the service would store the whole list as one message.
        await self._call("POST", "", batch, "application/vnd.microsoft.servicebus.json")

    async def receive(self, count: int, *, wait: int, hold: int) -> list[Received]:
        """The queue's lock duration hides a message, so `hold` is not sent."""
        taken: list[Received] = []
        while len(taken) < count:
            # Only the first call waits, so a message is not held while waiting for another.
            response = await self._call("POST", f"/head?timeout={0 if taken else wait}")
            if response.status_code == 204:
                break
            try:
                found = json.loads(response.headers["BrokerProperties"])
                receipt = f"{found['SequenceNumber']}/{found['LockToken']}"
                taken.append(Received(response.text, receipt, int(found["DeliveryCount"])))
            except (ValueError, LookupError, TypeError):
                raise PlatformError(
                    PLATFORM.name, response.status_code, "unexpected_answer"
                ) from None
        return taken

    async def finish(self, message: Received) -> None:
        await self._call("DELETE", f"/{message.receipt}")

    async def retry_later(self, message: Received, seconds: int) -> None:
        # Unlocking gives the message back at once; leaving it locked is the only wait there is.
        if not seconds:
            await self._call("PUT", f"/{message.receipt}")


def connect(http: httpx.AsyncClient) -> Queue:
    return ServiceBus(http, Settings.read())
