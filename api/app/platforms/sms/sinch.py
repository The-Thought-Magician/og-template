"""Sinch SMS, sent as a batch of one message with a bearer token.

Source: https://developers.sinch.com/docs/sms/api-reference/sms/batches (POST
/xms/v1/{service_plan_id}/batches, the Global API address us.sms.api.sinch.com, and the batch
fields from, to, body and type). The docs show the batch read as 200 OK; the create call is
taken as any 2xx, and the create status is not confirmed on that page.
"""

from dataclasses import dataclass

import httpx
from pydantic import SecretStr

from app.platforms import Platform, PlatformSettings, call
from app.platforms.sms import Sms, Texter

PLATFORM = Platform(
    name="Sinch",
    kind="backend",
    docs="https://developers.sinch.com/docs/sms/api-reference/sms/batches",
    tested="fake",
)


class Settings(PlatformSettings):
    sinch_service_plan_id: str
    sinch_api_token: SecretStr
    sms_from: str


@dataclass(frozen=True)
class Sinch:
    http: httpx.AsyncClient
    settings: Settings

    async def send(self, sms: Sms) -> None:
        # The service plan id is part of the address, as the docs show.
        url = f"https://us.sms.api.sinch.com/xms/v1/{self.settings.sinch_service_plan_id}/batches"
        request = self.http.build_request(
            "POST",
            url,
            json={
                "from": self.settings.sms_from,
                "to": [sms.to],
                "body": sms.text,
                "type": "mt_text",
            },
            headers={"Authorization": f"Bearer {self.settings.sinch_api_token.get_secret_value()}"},
        )
        await call(PLATFORM.name, self.http, request)


def connect(http: httpx.AsyncClient) -> Texter:
    return Sinch(http, Settings.read())
