"""Google Secret Manager. Reads the latest version."""

import base64
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any
from urllib.parse import quote, urlencode

import httpx

from app.platforms import Platform, PlatformError, call, gcp, read_answer
from app.platforms.secrets import Secrets
from app.platforms.tokens import Tokens

PLATFORM = Platform(
    name="Google Secret Manager",
    kind="devops",
    docs="https://cloud.google.com/secret-manager/docs/reference/rest/v1/projects.secrets.versions/access",
    tested="fake",
)
SCOPE = "https://www.googleapis.com/auth/cloud-platform"


class Settings(gcp.Settings):
    google_secrets_project: str


@dataclass(frozen=True)
class SecretManager:
    http: httpx.AsyncClient
    tokens: Tokens
    base: str

    async def _get(self, path: str) -> httpx.Response:
        token = await self.tokens.get(datetime.now(UTC))
        request = self.http.build_request(
            "GET", f"{self.base}{path}", headers={"Authorization": f"Bearer {token}"}
        )
        return await call(PLATFORM.name, self.http, request)

    async def read(self, name: str) -> str:
        response = await self._get(f"/{quote(name, safe='')}/versions/latest:access")
        data = read_answer(PLATFORM.name, response, "payload", "data")
        try:
            return base64.b64decode(str(data), validate=True).decode()
        except ValueError:
            raise PlatformError(PLATFORM.name, response.status_code, "not_text") from None

    async def names(self) -> list[str]:
        found: list[str] = []
        query = ""
        while True:
            response = await self._get(query)
            try:
                answer: Any = response.json()
                rows = answer.get("secrets", [])
                found += [str(row["name"]).rpartition("/")[2] for row in rows]
                following = answer.get("nextPageToken")
            except (ValueError, LookupError, TypeError, AttributeError):
                raise PlatformError(
                    PLATFORM.name, response.status_code, "unexpected_answer"
                ) from None
            if not following:
                return found
            query = f"?{urlencode({'pageToken': following})}"


def connect(http: httpx.AsyncClient) -> Secrets:
    settings = Settings.read()
    base = f"https://secretmanager.googleapis.com/v1/projects/{settings.google_secrets_project}/secrets"
    return SecretManager(http, gcp.tokens(http, settings, SCOPE), base)
