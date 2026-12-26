"""Twilio, sent through its Messages resource with HTTP Basic login.

Sources: https://www.twilio.com/docs/messaging/api/message-resource (POST Messages.json, the To,
From and Body parameters) and https://www.twilio.com/docs/usage/requests-to-twilio (Basic
authentication, Account SID as the username and Auth Token as the password).
"""

from dataclasses import dataclass

import httpx
from pydantic import SecretStr

from app.platforms import Platform, PlatformSettings, basic, call
from app.platforms.sms import Sms, Texter

PLATFORM = Platform(
    name="Twilio",
    kind="backend",
    docs="https://www.twilio.com/docs/messaging/api/message-resource",
    tested="fake",
)


class Settings(PlatformSettings):
    twilio_account_sid: str
    twilio_auth_token: SecretStr
    sms_from: str


@dataclass(frozen=True)
class Twilio:
    http: httpx.AsyncClient
    settings: Settings

    async def send(self, sms: Sms) -> None:
        url = f"https://api.twilio.com/2010-04-01/Accounts/{self.settings.twilio_account_sid}/Messages.json"
        request = self.http.build_request(
            "POST",
            url,
            data={"To": sms.to, "From": self.settings.sms_from, "Body": sms.text},
            headers={
                "Authorization": basic(
                    self.settings.twilio_account_sid,
                    self.settings.twilio_auth_token.get_secret_value(),
                )
            },
        )
        await call(PLATFORM.name, self.http, request)


def connect(http: httpx.AsyncClient) -> Texter:
    return Twilio(http, Settings.read())
