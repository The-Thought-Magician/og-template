"""Yandex SmartCaptcha, checked through its verify call."""

from dataclasses import dataclass

import httpx
from pydantic import SecretStr

from app.platforms import Platform, PlatformSettings, call, read_answer
from app.platforms.captcha import Checker

PLATFORM = Platform(
    name="Yandex SmartCaptcha",
    kind="frontend",
    docs="https://yandex.cloud/en/docs/smartcaptcha/concepts/validation",
    tested="fake",
)


class Settings(PlatformSettings):
    yandex_smartcaptcha_server_key: SecretStr


@dataclass(frozen=True)
class SmartCaptcha:
    http: httpx.AsyncClient
    settings: Settings

    async def passed(self, token: str) -> bool:
        secret = self.settings.yandex_smartcaptcha_server_key.get_secret_value()
        request = self.http.build_request(
            "POST",
            "https://smartcaptcha.cloud.yandex.ru/validate",
            data={"secret": secret, "token": token},
        )
        response = await call(PLATFORM.name, self.http, request)
        return read_answer(PLATFORM.name, response, "status") == "ok"


def connect(http: httpx.AsyncClient) -> Checker:
    return SmartCaptcha(http, Settings.read())
