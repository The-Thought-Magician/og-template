"""A Centrifugo server, through its HTTP API and, in the browser, its WebSocket protocol.

The browser's token names its one channel, and the server subscribes it.

https://centrifugal.dev/docs/server/server_api
https://centrifugal.dev/docs/server/authentication
https://centrifugal.dev/docs/transports/client_protocol
"""

import time
from collections.abc import Mapping, Sequence
from dataclasses import dataclass

import httpx
from pydantic import SecretStr

from app.platforms import Platform, PlatformError, PlatformSettings, call, hs256, read_answer
from app.platforms.realtime import Message, Realtime, State

PLATFORM = Platform(
    name="Centrifugo",
    kind="backend",
    docs="https://centrifugal.dev/docs/server/server_api",
    tested="fake",
)
TOKEN_SECONDS = 3600


class Settings(PlatformSettings):
    centrifugo_url: str
    centrifugo_api_key: SecretStr
    centrifugo_token_secret: SecretStr
    centrifugo_ws_url: str | None = None


def _refuse_errors(response: httpx.Response, answer: object) -> None:
    # A refusal comes with status 200.
    if not isinstance(answer, dict):
        raise PlatformError(PLATFORM.name, response.status_code, "unexpected_answer")
    if "error" in answer:
        error = answer["error"]
        code = error.get("code") if isinstance(error, dict) else None
        raise PlatformError(PLATFORM.name, response.status_code, str(code))


@dataclass(frozen=True)
class Centrifugo:
    http: httpx.AsyncClient
    api_url: str
    ws_url: str
    api_key: SecretStr
    token_secret: SecretStr

    async def _send(self, method: str, body: object) -> httpx.Response:
        request = self.http.build_request(
            "POST",
            f"{self.api_url}/api/{method}",
            json=body,
            headers={"x-api-key": self.api_key.get_secret_value()},
        )
        return await call(PLATFORM.name, self.http, request)

    def user_channel(self, user_id: str) -> str:
        return f"user-{user_id}"

    async def connection(self, channel: str) -> dict[str, str]:
        claims = {"sub": channel, "channels": [channel], "exp": int(time.time()) + TOKEN_SECONDS}
        return {
            "client": "centrifugo",
            "channel": channel,
            "url": f"{self.ws_url}/connection/websocket",
            "token": hs256.token(claims, self.token_secret.get_secret_value()),
        }

    async def publish(self, channel: str, event: str, data: Mapping[str, str]) -> None:
        response = await self._send("publish", _publication(channel, event, data))
        _refuse_errors(response, read_answer(PLATFORM.name, response))

    async def publish_many(self, messages: Sequence[Message]) -> None:
        commands = [{"publish": _publication(m.channel, m.event, m.data)} for m in messages]
        response = await self._send("batch", {"commands": commands})
        answer = read_answer(PLATFORM.name, response)
        _refuse_errors(response, answer)
        replies = read_answer(PLATFORM.name, response, "replies")
        if not isinstance(replies, list):
            raise PlatformError(PLATFORM.name, response.status_code, "unexpected_answer")
        for reply in replies:
            _refuse_errors(response, reply)

    async def state(self, channel: str) -> State:
        response = await self._send("presence_stats", {"channel": channel})
        _refuse_errors(response, read_answer(PLATFORM.name, response))
        clients = read_answer(PLATFORM.name, response, "result", "num_clients")
        users = read_answer(PLATFORM.name, response, "result", "num_users")
        if not isinstance(clients, int) or not isinstance(users, int):
            raise PlatformError(PLATFORM.name, response.status_code, "unexpected_answer")
        return State(clients > 0, users)


def _publication(channel: str, event: str, data: Mapping[str, str]) -> dict[str, object]:
    return {"channel": channel, "data": {"event": event, "data": dict(data)}}


def connect(http: httpx.AsyncClient) -> Realtime:
    settings = Settings.read()
    api = settings.centrifugo_url.rstrip("/")
    # http becomes ws and https becomes wss.
    ws = settings.centrifugo_ws_url or "ws" + api.removeprefix("http")
    return Centrifugo(
        http, api, ws.rstrip("/"), settings.centrifugo_api_key, settings.centrifugo_token_secret
    )
