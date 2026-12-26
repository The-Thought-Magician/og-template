"""Access tokens from an OAuth token endpoint, kept until shortly before they expire."""

import asyncio
from collections.abc import Callable
from datetime import datetime, timedelta

import httpx

from app.platforms import PlatformError, call

# A token is replaced this long before it expires, so it cannot run out on the way.
EARLY = timedelta(seconds=60)


class Tokens:
    def __init__(
        self,
        platform: str,
        http: httpx.AsyncClient,
        url: str,
        form: Callable[[datetime], dict[str, str]],
    ) -> None:
        self._platform = platform
        self._http = http
        self._url = url
        self._form = form
        self._lock = asyncio.Lock()
        self._token = ""
        self._renew_at: datetime | None = None

    async def get(self, now: datetime) -> str:
        # The lock makes requests that arrive together wait for one refresh.
        async with self._lock:
            if self._renew_at is None or now >= self._renew_at:
                request = self._http.build_request("POST", self._url, data=self._form(now))
                response = await call(self._platform, self._http, request)
                try:
                    body = response.json()
                    token = str(body["access_token"])
                    lifetime = timedelta(seconds=int(body["expires_in"]))
                except (ValueError, KeyError, TypeError):
                    raise PlatformError(
                        self._platform, response.status_code, "bad_token_response"
                    ) from None
                self._token = token
                self._renew_at = now + lifetime - EARLY
            return self._token
