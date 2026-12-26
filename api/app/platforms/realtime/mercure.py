"""A Mercure hub (the 1.0 protocol), with Server-Sent Events read by fetch in the browser.

The hub takes no token in the address, so the browser sends it as a header.

https://mercure.rocks/spec
https://mercure.rocks/docs/hub/config
"""

import json
import time
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from urllib.parse import quote

import httpx
from pydantic import SecretStr

from app.platforms import Platform, PlatformSettings, call, hs256
from app.platforms.realtime import Message, Realtime

PLATFORM = Platform(
    name="Mercure", kind="backend", docs="https://mercure.rocks/spec", tested="live"
)
TOKEN_SECONDS = 3600


class Settings(PlatformSettings):
    mercure_url: str
    mercure_public_url: str | None = None
    mercure_publisher_key: SecretStr
    mercure_subscriber_key: SecretStr
    mercure_issuer: str = "https://localhost"


@dataclass(frozen=True)
class Mercure:
    http: httpx.AsyncClient
    url: str
    public_url: str
    publisher_key: SecretStr
    subscriber_key: SecretStr
    issuer: str

    def _token(self, action: str, topic: str, audience: str, key: SecretStr) -> str:
        claims = {
            "iss": self.issuer,
            "aud": audience,
            "exp": int(time.time()) + TOKEN_SECONDS,
            "authorization_details": [
                {
                    "type": "https://mercure.rocks/authorization-detail",
                    "actions": [action],
                    "topics": [{"match": topic}],
                }
            ],
        }
        return hs256.token(claims, key.get_secret_value(), typ="at+jwt")

    def user_channel(self, user_id: str) -> str:
        return f"urn:user:{user_id}"

    async def connection(self, channel: str) -> dict[str, str]:
        return {
            "client": "mercure",
            "channel": channel,
            "url": f"{self.public_url}?match={quote(channel, safe='')}",
            "token": self._token("subscribe", channel, self.public_url, self.subscriber_key),
        }

    async def publish(self, channel: str, event: str, data: Mapping[str, str]) -> None:
        token = self._token("publish", channel, self.url, self.publisher_key)
        text = json.dumps({"event": event, "data": dict(data)}, separators=(",", ":"))
        request = self.http.build_request(
            "POST",
            self.url,
            data={"topic": channel, "data": text, "private": "on"},
            headers={"authorization": f"Bearer {token}"},
        )
        await call(PLATFORM.name, self.http, request)

    async def publish_many(self, messages: Sequence[Message]) -> None:
        for message in messages:
            await self.publish(message.channel, message.event, message.data)


def connect(http: httpx.AsyncClient) -> Realtime:
    settings = Settings.read()
    return Mercure(
        http,
        settings.mercure_url,
        settings.mercure_public_url or settings.mercure_url,
        settings.mercure_publisher_key,
        settings.mercure_subscriber_key,
        settings.mercure_issuer,
    )
