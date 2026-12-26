"""Google reCAPTCHA, checked through its verify call."""

from dataclasses import dataclass

import httpx
from pydantic import SecretStr

from app.platforms import Platform, PlatformSettings, call
from app.platforms.captcha import Checker, verdict

PLATFORM = Platform(
    name="Google reCAPTCHA",
    kind="frontend",
    docs="https://developers.google.com/recaptcha/docs/verify",
    tested="fake",
)


class Settings(PlatformSettings):
    recaptcha_secret_key: SecretStr


@dataclass(frozen=True)
class Recaptcha:
    http: httpx.AsyncClient
    settings: Settings

    async def passed(self, token: str) -> bool:
        secret = self.settings.recaptcha_secret_key.get_secret_value()
        request = self.http.build_request(
            "POST",
            "https://www.google.com/recaptcha/api/siteverify",
            data={"secret": secret, "response": token},
        )
        response = await call(PLATFORM.name, self.http, request)
        return verdict(PLATFORM.name, response)


def connect(http: httpx.AsyncClient) -> Checker:
    return Recaptcha(http, Settings.read())
