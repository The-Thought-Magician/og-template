"""SMSAPI, sent through its sms.do call with JSON answers."""

from dataclasses import dataclass

import httpx
from pydantic import SecretStr

from app.platforms import Platform, PlatformError, PlatformSettings, call, read_answer
from app.platforms.sms import Sms, Texter

PLATFORM = Platform(
    name="SMSAPI",
    kind="backend",
    docs="https://www.smsapi.com/docs/",
    tested="fake",
)


class Settings(PlatformSettings):
    smsapi_api_key: SecretStr
    sms_from: str


@dataclass(frozen=True)
class SmsApi:
    http: httpx.AsyncClient
    settings: Settings

    async def send(self, sms: Sms) -> None:
        request = self.http.build_request(
            "POST",
            "https://api.smsapi.com/sms.do",
            # The page writes recipients without the plus sign.
            data={
                "to": sms.to.removeprefix("+"),
                "message": sms.text,
                "from": self.settings.sms_from,
                "format": "json",
            },
            headers={"Authorization": f"Bearer {self.settings.smsapi_api_key.get_secret_value()}"},
        )
        response = await call(PLATFORM.name, self.http, request)
        # SMSAPI answers 200 and puts a refused message's error code in its list entry.
        if read_answer(PLATFORM.name, response, "list", 0, "error") is not None:
            raise PlatformError(PLATFORM.name, response.status_code, "send_failed")


def connect(http: httpx.AsyncClient) -> Texter:
    return SmsApi(http, Settings.read())
