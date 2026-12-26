"""46elks, sent through its SMS call with a basic login."""

from dataclasses import dataclass

import httpx
from pydantic import SecretStr

from app.platforms import Platform, PlatformSettings, basic, call
from app.platforms.sms import Sms, Texter

PLATFORM = Platform(
    name="46elks",
    kind="backend",
    docs="https://46elks.com/docs/send-sms",
    tested="fake",
)


class Settings(PlatformSettings):
    elks46_username: str
    elks46_password: SecretStr
    sms_from: str


@dataclass(frozen=True)
class Elks46:
    http: httpx.AsyncClient
    settings: Settings

    async def send(self, sms: Sms) -> None:
        password = self.settings.elks46_password.get_secret_value()
        request = self.http.build_request(
            "POST",
            "https://api.46elks.com/a1/sms",
            data={"from": self.settings.sms_from, "to": sms.to, "message": sms.text},
            headers={"Authorization": basic(self.settings.elks46_username, password)},
        )
        await call(PLATFORM.name, self.http, request)


def connect(http: httpx.AsyncClient) -> Texter:
    return Elks46(http, Settings.read())
