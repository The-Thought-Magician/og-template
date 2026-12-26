"""Pusher Channels, and any server that speaks its protocol, such as our own in deploy/live/.

https://pusher.com/docs/channels/library_auth_reference/rest-api/
https://pusher.com/docs/channels/library_auth_reference/auth-signatures/
https://pusher.com/docs/channels/server_api/webhooks/

Hosted Pusher needs PUSHER_CLUSTER. Our own server needs PUSHER_URL, and PUSHER_WS_URL too when
browsers reach it at another address.
"""

import hashlib
import hmac
import json
import time
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from urllib.parse import quote

import httpx
from pydantic import SecretStr

from app.platforms import Platform, PlatformError, PlatformSettings, call, read_answer
from app.platforms.realtime import Member, Message, Realtime, State, WebhookError, WebhookEvent

PLATFORM = Platform(
    name="Pusher Channels",
    kind="backend",
    docs="https://pusher.com/docs/channels/library_auth_reference/rest-api/",
    tested="fake",
)
# The most events that one batch request takes.
BATCH = 10


class Settings(PlatformSettings):
    pusher_app_id: str
    pusher_key: str
    pusher_secret: SecretStr
    pusher_cluster: str = "mt1"
    pusher_url: str | None = None
    pusher_ws_url: str | None = None


@dataclass(frozen=True)
class Pusher:
    http: httpx.AsyncClient
    app_id: str
    key: str
    secret: SecretStr
    api_url: str
    ws_url: str

    def _hmac(self, text: str | bytes) -> str:
        data = text.encode() if isinstance(text, str) else text
        return hmac.new(self.secret.get_secret_value().encode(), data, hashlib.sha256).hexdigest()

    async def _send(
        self, method: str, path: str, params: dict[str, str], body: object = None
    ) -> httpx.Response:
        content = b"" if body is None else json.dumps(body, separators=(",", ":")).encode()
        query = {
            "auth_key": self.key,
            "auth_timestamp": str(int(time.time())),
            "auth_version": "1.0",
            **params,
        }
        # Only a body is hashed: our own server refuses body_md5 on a request without one.
        if content:
            query["body_md5"] = hashlib.md5(content).hexdigest()
        path = f"/apps/{self.app_id}{path}"
        text = "&".join(f"{name}={query[name]}" for name in sorted(query))
        query["auth_signature"] = self._hmac(f"{method}\n{path}\n{text}")
        # Every value is ASCII that needs no escaping, so the address is what was signed.
        address = "&".join(f"{name}={value}" for name, value in query.items())
        request = self.http.build_request(
            method,
            f"{self.api_url}{path}?{address}",
            content=content or None,
            headers={"content-type": "application/json"} if content else None,
        )
        return await call(PLATFORM.name, self.http, request)

    def user_channel(self, user_id: str) -> str:
        return f"private-user-{user_id}"

    async def connection(self, channel: str) -> dict[str, str]:
        query = "protocol=7&client=og-template&version=1.0"
        return {
            "client": "pusher",
            "channel": channel,
            "url": f"{self.ws_url}/app/{self.key}?{query}",
        }

    async def publish(self, channel: str, event: str, data: Mapping[str, str]) -> None:
        body = {"name": event, "channels": [channel], "data": _text(data)}
        await self._send("POST", "/events", {}, body)

    async def publish_many(self, messages: Sequence[Message]) -> None:
        for start in range(0, len(messages), BATCH):
            batch = [
                {"name": m.event, "channel": m.channel, "data": _text(m.data)}
                for m in messages[start : start + BATCH]
            ]
            await self._send("POST", "/batch_events", {}, {"batch": batch})

    async def state(self, channel: str) -> State:
        presence = channel.startswith("presence-")
        params = {"info": "user_count"} if presence else {}
        path = f"/channels/{quote(channel, safe='_-=@,.;')}"
        response = await self._send("GET", path, params)
        occupied = read_answer(PLATFORM.name, response, "occupied")
        users = read_answer(PLATFORM.name, response, "user_count") if presence else None
        if not isinstance(occupied, bool) or not isinstance(users, int | None):
            raise PlatformError(PLATFORM.name, response.status_code, "unexpected_answer")
        return State(occupied, users)

    def sign(self, socket_id: str, channel: str, member: Member | None = None) -> dict[str, str]:
        parts = [socket_id, channel]
        extra: dict[str, str] = {}
        if member:
            data = {"user_id": member.user_id, "user_info": dict(member.info)}
            extra["channel_data"] = json.dumps(data, separators=(",", ":"))
            parts.append(extra["channel_data"])
        return {"auth": f"{self.key}:{self._hmac(':'.join(parts))}", **extra}

    def check_webhook(self, body: bytes, headers: Mapping[str, str]) -> list[WebhookEvent]:
        signature = headers.get("x-pusher-signature", "")
        if headers.get("x-pusher-key") != self.key or not hmac.compare_digest(
            signature.encode(), self._hmac(body).encode()
        ):
            raise WebhookError("The webhook signature is not valid.")
        try:
            return [WebhookEvent(e["name"], e["channel"]) for e in json.loads(body)["events"]]
        except (ValueError, KeyError, TypeError):
            raise WebhookError("The webhook body is not valid.") from None


def _text(data: Mapping[str, str]) -> str:
    return json.dumps(dict(data), separators=(",", ":"))


def connect(http: httpx.AsyncClient) -> Realtime:
    settings = Settings.read()
    cluster = settings.pusher_cluster
    api = settings.pusher_url or f"https://api-{cluster}.pusher.com"
    # http becomes ws and https becomes wss.
    derived = (
        "ws" + settings.pusher_url.removeprefix("http")
        if settings.pusher_url
        else f"wss://ws-{cluster}.pusher.com"
    )
    return Pusher(
        http,
        settings.pusher_app_id,
        settings.pusher_key,
        settings.pusher_secret,
        api.rstrip("/"),
        (settings.pusher_ws_url or derived).rstrip("/"),
    )
