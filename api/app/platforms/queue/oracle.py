"""Oracle Cloud Infrastructure Queue, through its messages endpoint.

The paths and fields are those of Oracle's own library, as its reference page needs a browser:
https://github.com/oracle/oci-python-sdk/blob/master/src/oci/queue/queue_client.py
https://docs.oracle.com/en-us/iaas/Content/queue/publish-messages.htm
"""

from dataclasses import dataclass
from datetime import UTC, datetime
from itertools import batched
from urllib.parse import quote, urlencode

import httpx
from pydantic import SecretStr

from app.platforms import Platform, PlatformError, PlatformSettings, call, oracle, read_answer
from app.platforms.queue import Queue, Received

PLATFORM = Platform(
    name="Oracle Cloud Infrastructure Queue",
    kind="backend",
    docs="https://docs.oracle.com/en-us/iaas/Content/queue/publish-messages.htm",
    tested="fake",
)


class Settings(PlatformSettings):
    oracle_queue_endpoint: str
    oracle_queue_id: str
    oci_tenancy_id: str
    oci_user_id: str
    oci_key_fingerprint: str
    oci_private_key_file: str
    oci_private_key_passphrase: SecretStr | None = None


@dataclass(frozen=True)
class OracleQueue:
    http: httpx.AsyncClient
    settings: Settings

    async def _call(
        self, method: str, path: str = "", values: dict[str, object] | None = None
    ) -> httpx.Response:
        settings = self.settings
        url = (
            f"{settings.oracle_queue_endpoint.rstrip('/')}/20210201/queues/"
            f"{settings.oracle_queue_id}/messages{path}"
        )
        request = self.http.build_request(method, url, json=values, timeout=40)
        secret = settings.oci_private_key_passphrase
        request.headers.update(
            oracle.sign(
                method,
                request.url,
                dict(request.headers),
                request.content,
                key_id=f"{settings.oci_tenancy_id}/{settings.oci_user_id}/"
                f"{settings.oci_key_fingerprint}",
                private_key=oracle.read_key(
                    settings.oci_private_key_file, secret.get_secret_value() if secret else None
                ),
                when=datetime.now(UTC),
            )
        )
        return await call(PLATFORM.name, self.http, request)

    async def _put(self, bodies: list[str]) -> None:
        messages = [{"content": body} for body in bodies]
        response = await self._call("POST", values={"messages": messages})
        read_answer(PLATFORM.name, response, "messages")

    async def send(self, body: str) -> None:
        await self._put([body])

    async def send_many(self, bodies: list[str]) -> None:
        for group in batched(bodies, 20, strict=False):
            await self._put(list(group))

    async def receive(self, count: int, *, wait: int, hold: int) -> list[Received]:
        query = urlencode(
            {
                "limit": min(count, 20),
                "timeoutInSeconds": min(wait, 30),
                "visibilityInSeconds": hold,
            }
        )
        response = await self._call("GET", f"?{query}")
        try:
            return [
                Received(found["content"], found["receipt"], int(found["deliveryCount"]))
                for found in response.json()["messages"]
            ]
        except (ValueError, LookupError, TypeError):
            raise PlatformError(PLATFORM.name, response.status_code, "unexpected_answer") from None

    async def finish(self, message: Received) -> None:
        await self._call("DELETE", f"/{quote(message.receipt, safe='')}")

    async def retry_later(self, message: Received, seconds: int) -> None:
        await self._call(
            "PUT", f"/{quote(message.receipt, safe='')}", {"visibilityInSeconds": seconds}
        )


def connect(http: httpx.AsyncClient) -> Queue:
    return OracleQueue(http, Settings.read())
