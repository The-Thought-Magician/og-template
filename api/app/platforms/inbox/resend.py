"""Resend receiving, read through its received emails API."""

import asyncio
from collections.abc import AsyncIterator
from dataclasses import dataclass
from urllib.parse import quote

import httpx
from pydantic import SecretStr

from app.platforms import Platform, PlatformError, PlatformSettings, call
from app.platforms.inbox import Received, Source, Unfetchable

# The same name as the sending side, so the platform counts once. The folder says it receives.
PLATFORM = Platform(
    name="Resend",
    kind="backend",
    docs="https://resend.com/docs/api-reference/emails/retrieve-received-email",
    tested="live",
)
API = "https://api.resend.com/emails/receiving"
MAX_RAW = 40 * 1024 * 1024
# The rate limit is counted per second, so a short pause is enough.
PAUSE = 1.0
TRIES = 5


def above_quota(response: httpx.Response) -> str | None:
    """The one refusal that is about the message itself, so asking again is pointless."""
    try:
        name = response.json()["name"]
    except (ValueError, KeyError, TypeError):
        return None
    return name if name == "email_above_quota" else None


class Settings(PlatformSettings):
    resend_api_key: SecretStr


@dataclass(frozen=True)
class ResendInbox:
    http: httpx.AsyncClient
    settings: Settings

    async def pages(self) -> AsyncIterator[list[str]]:
        params = {"limit": "100"}
        while True:
            page = (await self._get(API, params)).json()
            ids = [item["id"] for item in page["data"]]
            yield ids
            if not page["has_more"] or not ids:
                return
            params["after"] = ids[-1]

    async def fetch(self, message_id: str) -> Received:
        try:
            email = (await self._get(f"{API}/{quote(message_id, safe='')}")).json()
        except PlatformError as error:
            if error.http_status == 404 or error.code == "email_above_quota":
                raise Unfetchable(PLATFORM.name, error.http_status, error.code) from None
            raise
        if not email["raw"]:
            raise Unfetchable(PLATFORM.name, code="NoRawMessage")
        recipients = [
            address
            for field in ("to", "cc", "bcc", "received_for")
            for address in email.get(field) or []
        ]
        raw = await self._download(email["raw"]["download_url"])
        return Received(message_id, list(dict.fromkeys(recipients)), raw)

    async def _get(self, url: str, params: dict[str, str] | None = None) -> httpx.Response:
        key = self.settings.resend_api_key.get_secret_value()
        request = self.http.build_request(
            "GET", url, params=params, headers={"Authorization": f"Bearer {key}"}
        )
        tries = TRIES
        while True:
            try:
                return await call(PLATFORM.name, self.http, request, above_quota)
            except PlatformError as error:
                tries -= 1
                if error.http_status != 429 or not tries:
                    raise
            await asyncio.sleep(PAUSE)

    async def _download(self, url: str) -> bytes:
        """The address is signed and belongs to a file host, so it never gets the API key."""
        if not url.startswith("https://"):
            raise Unfetchable(PLATFORM.name, code="NotHttps")
        raw = bytearray()
        try:
            async with self.http.stream("GET", url, follow_redirects=False) as response:
                if not response.is_success:
                    raise PlatformError(PLATFORM.name, response.status_code)
                async for chunk in response.aiter_bytes():
                    raw += chunk
                    if len(raw) > MAX_RAW:
                        raise Unfetchable(PLATFORM.name, code="TooLarge")
        except httpx.HTTPError as error:
            raise PlatformError(PLATFORM.name, code=type(error).__name__) from None
        return bytes(raw)


def connect(http: httpx.AsyncClient) -> Source:
    return ResendInbox(http, Settings.read())
