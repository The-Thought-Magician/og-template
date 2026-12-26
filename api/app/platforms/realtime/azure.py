"""Azure Web PubSub, through its REST API and, in the browser, a plain WebSocket.

A user's channel is their Web PubSub user id, so the browser can receive nothing else.

https://learn.microsoft.com/en-us/azure/azure-web-pubsub/reference-rest-api-data-plane
https://learn.microsoft.com/en-us/azure/azure-web-pubsub/howto-generate-client-access-url
"""

import time
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from urllib.parse import quote

import httpx
from pydantic import SecretStr

from app.platforms import Platform, PlatformError, PlatformSettings, call, hs256, read_answer
from app.platforms.realtime import Message, Realtime, State

PLATFORM = Platform(
    name="Azure Web PubSub",
    kind="backend",
    docs="https://learn.microsoft.com/en-us/azure/azure-web-pubsub/reference-rest-api-data-plane",
    tested="fake",
)
VERSION = "api-version=2024-01-01"
TOKEN_SECONDS = 3600


class Settings(PlatformSettings):
    azure_webpubsub_endpoint: str
    azure_webpubsub_key: SecretStr
    azure_webpubsub_hub: str = "app"


@dataclass(frozen=True)
class Azure:
    http: httpx.AsyncClient
    endpoint: str
    key: SecretStr
    hub: str

    async def _send(self, method: str, path: str, body: object = None) -> httpx.Response:
        request = self.http.build_request(
            method, f"{self.endpoint}/api/hubs/{self.hub}{path}", json=body
        )
        # The service accepts a token only for the address written in it.
        claims = {"aud": str(request.url), "exp": int(time.time()) + TOKEN_SECONDS}
        signed = hs256.token(claims, self.key.get_secret_value())
        request.headers["authorization"] = f"Bearer {signed}"
        return await call(PLATFORM.name, self.http, request)

    def user_channel(self, user_id: str) -> str:
        return f"user-{user_id}"

    async def connection(self, channel: str) -> dict[str, str]:
        minutes = TOKEN_SECONDS // 60
        path = f"/:generateToken?userId={quote(channel, safe='')}&minutesToExpire={minutes}"
        response = await self._send("POST", f"{path}&{VERSION}")
        token = read_answer(PLATFORM.name, response, "token")
        if not isinstance(token, str):
            raise PlatformError(PLATFORM.name, response.status_code, "unexpected_answer")
        # http becomes ws and https becomes wss.
        address = "ws" + self.endpoint.removeprefix("http")
        url = f"{address}/client/hubs/{self.hub}?access_token={token}"
        return {"client": "azure", "channel": channel, "url": url}

    async def publish(self, channel: str, event: str, data: Mapping[str, str]) -> None:
        path = f"/users/{quote(channel, safe='')}/:send?{VERSION}"
        await self._send("POST", path, {"event": event, "data": dict(data)})

    async def publish_many(self, messages: Sequence[Message]) -> None:
        for message in messages:
            await self.publish(message.channel, message.event, message.data)

    async def state(self, channel: str) -> State:
        try:
            await self._send("HEAD", f"/users/{quote(channel, safe='')}?{VERSION}")
        except PlatformError as error:
            if error.http_status == 404:
                return State(False)
            raise
        return State(True)


def connect(http: httpx.AsyncClient) -> Realtime:
    settings = Settings.read()
    return Azure(
        http,
        settings.azure_webpubsub_endpoint.rstrip("/"),
        settings.azure_webpubsub_key,
        settings.azure_webpubsub_hub,
    )
