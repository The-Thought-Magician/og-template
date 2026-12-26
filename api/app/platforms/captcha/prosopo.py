"""Prosopo Procaptcha, checked through its verify call."""

from dataclasses import dataclass

import httpx
from pydantic import SecretStr

from app.platforms import Platform, PlatformSettings, call, read_answer
from app.platforms.captcha import Checker

PLATFORM = Platform(
    name="Prosopo Procaptcha",
    kind="frontend",
    docs="https://docs.prosopo.io/en/basics/server-side-verification/",
    tested="fake",
)


class Settings(PlatformSettings):
    prosopo_secret_key: SecretStr


@dataclass(frozen=True)
class Prosopo:
    http: httpx.AsyncClient
    settings: Settings

    async def passed(self, token: str) -> bool:
        secret = self.settings.prosopo_secret_key.get_secret_value()
        request = self.http.build_request(
            "POST",
            "https://api.prosopo.io/siteverify",
            json={"secret": secret, "token": token},
        )
        response = await call(PLATFORM.name, self.http, request)
        return read_answer(PLATFORM.name, response, "verified") is True


def connect(http: httpx.AsyncClient) -> Checker:
    return Prosopo(http, Settings.read())
