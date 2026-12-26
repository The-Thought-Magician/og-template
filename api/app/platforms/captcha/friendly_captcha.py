"""Friendly Captcha, checked through its verify call."""

from dataclasses import dataclass

import httpx
from pydantic import SecretStr

from app.platforms import Platform, PlatformSettings, call, read_answer
from app.platforms.captcha import Checker

PLATFORM = Platform(
    name="Friendly Captcha",
    kind="frontend",
    docs="https://developer.friendlycaptcha.com/docs/v2/getting-started/verify",
    tested="fake",
)


class Settings(PlatformSettings):
    friendly_captcha_api_key: SecretStr


@dataclass(frozen=True)
class FriendlyCaptcha:
    http: httpx.AsyncClient
    settings: Settings

    async def passed(self, token: str) -> bool:
        secret = self.settings.friendly_captcha_api_key.get_secret_value()
        request = self.http.build_request(
            "POST",
            "https://global.frcapi.com/api/v2/captcha/siteverify",
            json={"response": token},
            headers={"X-API-Key": secret},
        )
        response = await call(PLATFORM.name, self.http, request)
        return read_answer(PLATFORM.name, response, "success") is True


def connect(http: httpx.AsyncClient) -> Checker:
    return FriendlyCaptcha(http, Settings.read())
