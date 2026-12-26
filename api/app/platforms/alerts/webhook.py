"""The one sender for chat webhooks: a secret address that takes a JSON message.

A chat message cannot be closed, so none of them resolves.
"""

from collections.abc import Callable
from dataclasses import dataclass

import httpx

from app.platforms import call
from app.platforms.alerts import Alert


@dataclass(frozen=True)
class Webhook:
    platform: str
    http: httpx.AsyncClient
    url: str
    body: Callable[[Alert], object]

    async def raise_alert(self, alert: Alert) -> None:
        request = self.http.build_request("POST", self.url, json=self.body(alert))
        await call(self.platform, self.http, request)


def text(alert: Alert) -> object:
    """The body of most chats."""
    return {"text": alert.line}
