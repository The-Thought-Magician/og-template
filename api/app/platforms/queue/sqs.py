"""Amazon SQS, and any server with the same API, such as this project's `python -m app.cloud`.

The queue's address chooses the server. Use a standard queue, not a FIFO one.

https://docs.aws.amazon.com/AWSSimpleQueueService/latest/APIReference/Welcome.html
"""

from dataclasses import dataclass
from datetime import UTC, datetime
from itertools import batched
from typing import Any

import httpx
from pydantic import SecretStr

from app.platforms import Platform, PlatformError, PlatformSettings, call, read_answer
from app.platforms.aws import sign
from app.platforms.queue import Queue, Received

PLATFORM = Platform(
    name="Amazon SQS",
    kind="backend",
    docs="https://docs.aws.amazon.com/AWSSimpleQueueService/latest/APIReference/API_SendMessage.html",
    tested="fake",
)


class Settings(PlatformSettings):
    sqs_queue_url: str
    sqs_region: str
    sqs_access_key_id: SecretStr
    sqs_secret_access_key: SecretStr


@dataclass(frozen=True)
class Sqs:
    http: httpx.AsyncClient
    settings: Settings

    async def _call(self, action: str, values: dict[str, object]) -> httpx.Response:
        url = httpx.URL(self.settings.sqs_queue_url).copy_with(path="/")
        request = self.http.build_request(
            "POST",
            url,
            json={"QueueUrl": self.settings.sqs_queue_url} | values,
            headers={
                "Content-Type": "application/x-amz-json-1.0",
                "X-Amz-Target": f"AmazonSQS.{action}",
            },
            # A long poll answers only when a message comes or its wait ends.
            timeout=30,
        )
        request.headers.update(
            sign(
                "POST",
                url,
                {name: request.headers[name] for name in ("content-type", "x-amz-target")},
                request.content,
                access_key=self.settings.sqs_access_key_id.get_secret_value(),
                secret_key=self.settings.sqs_secret_access_key.get_secret_value(),
                region=self.settings.sqs_region,
                service="sqs",
                when=datetime.now(UTC),
            )
        )
        return await call(PLATFORM.name, self.http, request)

    async def send(self, body: str) -> None:
        response = await self._call("SendMessage", {"MessageBody": body})
        read_answer(PLATFORM.name, response, "MessageId")

    async def send_many(self, bodies: list[str]) -> None:
        for group in batched(bodies, 10, strict=False):
            entries = [{"Id": str(n), "MessageBody": body} for n, body in enumerate(group)]
            response = await self._call("SendMessageBatch", {"Entries": entries})
            # A batch answers 200 even when some entries were refused.
            if len(_listed(response, "Successful")) != len(group):
                raise PlatformError(PLATFORM.name, response.status_code, "batch_entry_failed")

    async def receive(self, count: int, *, wait: int, hold: int) -> list[Received]:
        response = await self._call(
            "ReceiveMessage",
            {
                "MaxNumberOfMessages": min(count, 10),
                "WaitTimeSeconds": min(wait, 20),
                "VisibilityTimeout": hold,
                "MessageSystemAttributeNames": ["ApproximateReceiveCount"],
            },
        )
        try:
            return [
                Received(
                    found["Body"],
                    found["ReceiptHandle"],
                    int(found["Attributes"]["ApproximateReceiveCount"]),
                )
                for found in _listed(response, "Messages")
            ]
        except (LookupError, TypeError, ValueError):
            raise PlatformError(PLATFORM.name, response.status_code, "unexpected_answer") from None

    async def finish(self, message: Received) -> None:
        await self._call("DeleteMessage", {"ReceiptHandle": message.receipt})

    async def retry_later(self, message: Received, seconds: int) -> None:
        await self._call(
            "ChangeMessageVisibility",
            {"ReceiptHandle": message.receipt, "VisibilityTimeout": min(seconds, 43200)},
        )


def _listed(response: httpx.Response, key: str) -> list[dict[str, Any]]:
    """A list of the answer. Amazon leaves an empty one out."""
    try:
        return list(response.json().get(key, []))
    except (ValueError, AttributeError, TypeError):
        raise PlatformError(PLATFORM.name, response.status_code, "unexpected_answer") from None


def connect(http: httpx.AsyncClient) -> Queue:
    return Sqs(http, Settings.read())
