"""Ably, through its REST API and, in the browser, Server-Sent Events.

https://ably.com/docs/api/rest-api
https://ably.com/docs/api/sse
https://ably.com/docs/auth/token/jwt
"""

import json
import time
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from urllib.parse import quote

import httpx
from pydantic import SecretStr

from app.platforms import (
    Platform,
    PlatformError,
    PlatformSettings,
    basic,
    call,
    hs256,
    read_answer,
)
from app.platforms.realtime import Message, Realtime, State

PLATFORM = Platform(
    name="Ably", kind="backend", docs="https://ably.com/docs/api/rest-api", tested="fake"
)
API = "https://main.realtime.ably.net"
TOKEN_SECONDS = 3600


class Settings(PlatformSettings):
    ably_api_key: SecretStr


def _code(response: httpx.Response) -> str | None:
    try:
        return str(int(response.json()["error"]["code"]))
    except (ValueError, KeyError, TypeError):
        return None


def _message(event: str, data: Mapping[str, str]) -> dict[str, str]:
    return {"name": event, "data": json.dumps(dict(data), separators=(",", ":"))}


@dataclass(frozen=True)
class Ably:
    http: httpx.AsyncClient
    key: SecretStr

    async def _send(self, method: str, path: str, body: object = None) -> httpx.Response:
        name, _, secret = self.key.get_secret_value().partition(":")
        request = self.http.build_request(
            method,
            API + path,
            json=body,
            headers={"authorization": basic(name, secret), "x-ably-version": "1.2"},
        )
        return await call(PLATFORM.name, self.http, request, _code)

    def user_channel(self, user_id: str) -> str:
        return f"private:user-{user_id}"

    async def connection(self, channel: str) -> dict[str, str]:
        name, _, secret = self.key.get_secret_value().partition(":")
        now = int(time.time())
        claims = {
            "iat": now,
            "exp": now + TOKEN_SECONDS,
            "x-ably-capability": json.dumps({channel: ["subscribe"]}, separators=(",", ":")),
        }
        return {
            "client": "ably",
            "channel": channel,
            "url": f"{API}/event-stream",
            "token": hs256.token(claims, secret, kid=name),
        }

    async def publish(self, channel: str, event: str, data: Mapping[str, str]) -> None:
        path = f"/channels/{quote(channel, safe='')}/messages"
        await self._send("POST", path, _message(event, data))

    async def publish_many(self, messages: Sequence[Message]) -> None:
        batch = [{"channels": m.channel, "messages": _message(m.event, m.data)} for m in messages]
        await self._send("POST", "/messages", batch)

    async def state(self, channel: str) -> State:
        response = await self._send("GET", f"/channels/{quote(channel, safe='')}")
        active = read_answer(PLATFORM.name, response, "status", "isActive")
        if not isinstance(active, bool):
            raise PlatformError(PLATFORM.name, response.status_code, "unexpected_answer")
        return State(active)


def connect(http: httpx.AsyncClient) -> Realtime:
    return Ably(http, Settings.read().ably_api_key)
