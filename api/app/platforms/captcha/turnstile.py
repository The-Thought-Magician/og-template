"""Cloudflare Turnstile, checked through its verify call."""

from dataclasses import dataclass

import httpx
from pydantic import SecretStr

from app.platforms import Platform, PlatformSettings, call
from app.platforms.captcha import Checker, verdict

PLATFORM = Platform(
    name="Cloudflare Turnstile",
    kind="frontend",
    docs="https://developers.cloudflare.com/turnstile/get-started/server-side-validation/",
    tested="fake",
)


class Settings(PlatformSettings):
    turnstile_secret_key: SecretStr


@dataclass(frozen=True)
class Turnstile:
    http: httpx.AsyncClient
    settings: Settings

    async def passed(self, token: str) -> bool:
        secret = self.settings.turnstile_secret_key.get_secret_value()
        request = self.http.build_request(
            "POST",
            "https://challenges.cloudflare.com/turnstile/v0/siteverify",
            data={"secret": secret, "response": token},
        )
        response = await call(PLATFORM.name, self.http, request)
        return verdict(PLATFORM.name, response)


def connect(http: httpx.AsyncClient) -> Checker:
    return Turnstile(http, Settings.read())
