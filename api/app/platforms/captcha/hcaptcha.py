"""hCaptcha, checked through its verify call."""

from dataclasses import dataclass

import httpx
from pydantic import SecretStr

from app.platforms import Platform, PlatformSettings, call
from app.platforms.captcha import Checker, verdict

PLATFORM = Platform(
    name="hCaptcha",
    kind="frontend",
    docs="https://docs.hcaptcha.com/",
    tested="fake",
)


class Settings(PlatformSettings):
    hcaptcha_secret_key: SecretStr


@dataclass(frozen=True)
class HCaptcha:
    http: httpx.AsyncClient
    settings: Settings

    async def passed(self, token: str) -> bool:
        secret = self.settings.hcaptcha_secret_key.get_secret_value()
        request = self.http.build_request(
            "POST",
            "https://api.hcaptcha.com/siteverify",
            data={"secret": secret, "response": token},
        )
        response = await call(PLATFORM.name, self.http, request)
        return verdict(PLATFORM.name, response)


def connect(http: httpx.AsyncClient) -> Checker:
    return HCaptcha(http, Settings.read())
