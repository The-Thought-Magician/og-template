"""Azure Key Vault secrets. Reads the latest version."""

from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any
from urllib.parse import quote

import httpx

from app.platforms import Platform, PlatformError, azure, call, read_answer
from app.platforms.secrets import Secrets
from app.platforms.tokens import Tokens

PLATFORM = Platform(
    name="Azure Key Vault",
    kind="devops",
    docs="https://learn.microsoft.com/en-us/rest/api/keyvault/secrets/get-secret/get-secret",
    tested="fake",
)
SCOPE = "https://vault.azure.net/.default"
VERSION = "api-version=2025-07-01"


class Settings(azure.Settings):
    azure_key_vault_url: str


@dataclass(frozen=True)
class KeyVault:
    http: httpx.AsyncClient
    tokens: Tokens
    base: str

    async def _get(self, url: str) -> httpx.Response:
        token = await self.tokens.get(datetime.now(UTC))
        request = self.http.build_request("GET", url, headers={"Authorization": f"Bearer {token}"})
        return await call(PLATFORM.name, self.http, request)

    async def read(self, name: str) -> str:
        response = await self._get(f"{self.base}/secrets/{quote(name, safe='')}?{VERSION}")
        return str(read_answer(PLATFORM.name, response, "value"))

    async def names(self) -> list[str]:
        found: list[str] = []
        url = f"{self.base}/secrets?{VERSION}"
        while url:
            response = await self._get(url)
            try:
                answer: Any = response.json()
                found += [str(row["id"]).rpartition("/")[2] for row in answer["value"]]
                url = str(answer.get("nextLink") or "")
                # The address comes from the answer, so the token must not follow it elsewhere.
                if url and httpx.URL(url).host != httpx.URL(self.base).host:
                    raise ValueError
                if url and not url.startswith("https://"):
                    raise ValueError
            except (ValueError, LookupError, TypeError, AttributeError, httpx.InvalidURL):
                raise PlatformError(
                    PLATFORM.name, response.status_code, "unexpected_answer"
                ) from None
        return found


def connect(http: httpx.AsyncClient) -> Secrets:
    settings = Settings.read()
    return KeyVault(
        http, azure.tokens(http, settings, SCOPE), settings.azure_key_vault_url.rstrip("/")
    )
