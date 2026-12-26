"""Doppler. Reads a secret's computed value, with references filled in."""

from dataclasses import dataclass

import httpx
from pydantic import SecretStr

from app.platforms import Platform, PlatformError, PlatformSettings, call, read_answer
from app.platforms.secrets import Secrets

PLATFORM = Platform(
    name="Doppler",
    kind="devops",
    docs="https://docs.doppler.com/reference/secrets-get",
    tested="fake",
)


class Settings(PlatformSettings):
    doppler_token: SecretStr
    doppler_project: str
    doppler_config: str


@dataclass(frozen=True)
class Doppler:
    http: httpx.AsyncClient
    settings: Settings

    async def _get(self, path: str, **more: str) -> httpx.Response:
        settings = self.settings
        request = self.http.build_request(
            "GET",
            f"https://api.doppler.com/v3/configs/config/{path}",
            params={
                "project": settings.doppler_project,
                "config": settings.doppler_config,
                **more,
            },
            headers={"Authorization": f"Bearer {settings.doppler_token.get_secret_value()}"},
        )
        return await call(PLATFORM.name, self.http, request)

    async def read(self, name: str) -> str:
        response = await self._get("secret", name=name)
        value = read_answer(PLATFORM.name, response, "value", "computed")
        if not isinstance(value, str):
            raise PlatformError(PLATFORM.name, response.status_code, "unexpected_answer")
        return value

    async def names(self) -> list[str]:
        response = await self._get("secrets/names")
        found = read_answer(PLATFORM.name, response, "names")
        if not isinstance(found, list):
            raise PlatformError(PLATFORM.name, response.status_code, "unexpected_answer")
        return [str(name) for name in found]


def connect(http: httpx.AsyncClient) -> Secrets:
    return Doppler(http, Settings.read())
