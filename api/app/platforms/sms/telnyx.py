"""Telnyx, sent through its messages API."""

from dataclasses import dataclass

import httpx
from pydantic import SecretStr

from app.platforms import Platform, PlatformSettings, call
from app.platforms.sms import Sms, Texter

PLATFORM = Platform(
    name="Telnyx",
    kind="backend",
    docs="https://developers.telnyx.com/api-reference/messages/send-a-message",
    tested="fake",
)


class Settings(PlatformSettings):
    telnyx_api_key: SecretStr
    sms_from: str


@dataclass(frozen=True)
class Telnyx:
    http: httpx.AsyncClient
    settings: Settings

    async def send(self, sms: Sms) -> None:
        request = self.http.build_request(
            "POST",
            "https://api.telnyx.com/v2/messages",
            json={"from": self.settings.sms_from, "to": sms.to, "text": sms.text},
            headers={"Authorization": f"Bearer {self.settings.telnyx_api_key.get_secret_value()}"},
        )
        await call(PLATFORM.name, self.http, request)


def connect(http: httpx.AsyncClient) -> Texter:
    return Telnyx(http, Settings.read())
