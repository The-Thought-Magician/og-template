"""Vonage SMS API (legacy), sent with the account's API key and secret in the form.

Source: https://developer.vonage.com/en/api/sms (POST /sms/:format, with the json format, the
required parameters from, to, api_key, api_secret and text, and the answer whose messages list
holds a status of "0" when the message was sent).
"""

from dataclasses import dataclass

import httpx
from pydantic import SecretStr

from app.platforms import Platform, PlatformError, PlatformSettings, call, read_answer
from app.platforms.sms import Sms, Texter

PLATFORM = Platform(
    name="Vonage",
    kind="backend",
    docs="https://developer.vonage.com/en/api/sms",
    tested="fake",
)
URL = "https://rest.nexmo.com/sms/json"


class Settings(PlatformSettings):
    vonage_api_key: str
    vonage_api_secret: SecretStr
    sms_from: str


@dataclass(frozen=True)
class Vonage:
    http: httpx.AsyncClient
    settings: Settings

    async def send(self, sms: Sms) -> None:
        request = self.http.build_request(
            "POST",
            URL,
            data={
                "api_key": self.settings.vonage_api_key,
                "api_secret": self.settings.vonage_api_secret.get_secret_value(),
                "from": self.settings.sms_from,
                "to": sms.to,
                "text": sms.text,
            },
        )
        response = await call(PLATFORM.name, self.http, request)
        # Vonage answers 200 and puts a refused message's status in its list entry; "0" is sent.
        if read_answer(PLATFORM.name, response, "messages", 0, "status") != "0":
            raise PlatformError(PLATFORM.name, response.status_code, "send_failed")


def connect(http: httpx.AsyncClient) -> Texter:
    return Vonage(http, Settings.read())
