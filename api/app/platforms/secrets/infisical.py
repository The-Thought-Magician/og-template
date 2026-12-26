"""Infisical. INFISICAL_TOKEN is an access token, such as a machine identity gets."""

from dataclasses import dataclass
from urllib.parse import quote

import httpx
from pydantic import SecretStr

from app.platforms import Platform, PlatformError, PlatformSettings, call, read_answer
from app.platforms.secrets import Secrets

PLATFORM = Platform(
    name="Infisical",
    kind="devops",
    docs="https://infisical.com/docs/api-reference/endpoints/secrets/read",
    tested="fake",
)


class Settings(PlatformSettings):
    infisical_token: SecretStr
    infisical_project_id: str
    infisical_environment: str
    infisical_path: str = "/"
    infisical_url: str = "https://us.infisical.com"


@dataclass(frozen=True)
class Infisical:
    http: httpx.AsyncClient
    settings: Settings

    async def _get(self, tail: str, **more: str) -> httpx.Response:
        settings = self.settings
        request = self.http.build_request(
            "GET",
            f"{settings.infisical_url.rstrip('/')}/api/v4/secrets{tail}",
            params={
                "projectId": settings.infisical_project_id,
                "environment": settings.infisical_environment,
                "secretPath": settings.infisical_path,
                **more,
            },
            headers={"Authorization": f"Bearer {settings.infisical_token.get_secret_value()}"},
        )
        return await call(PLATFORM.name, self.http, request)

    async def read(self, name: str) -> str:
        response = await self._get(f"/{quote(name, safe='')}")
        secret = read_answer(PLATFORM.name, response, "secret")
        if not isinstance(secret, dict) or not isinstance(secret.get("secretValue"), str):
            raise PlatformError(PLATFORM.name, response.status_code, "unexpected_answer")
        # A token that may not see values gets a placeholder in their place.
        if secret.get("secretValueHidden"):
            raise PlatformError(PLATFORM.name, response.status_code, "value_hidden")
        return str(secret["secretValue"])

    async def names(self) -> list[str]:
        response = await self._get("", viewSecretValue="false")
        rows = read_answer(PLATFORM.name, response, "secrets")
        try:
            if not isinstance(rows, list):
                raise TypeError
            return [str(row["secretKey"]) for row in rows]
        except (LookupError, TypeError):
            raise PlatformError(PLATFORM.name, response.status_code, "unexpected_answer") from None


def connect(http: httpx.AsyncClient) -> Secrets:
    return Infisical(http, Settings.read())
