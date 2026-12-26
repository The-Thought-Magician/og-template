"""AWS Secrets Manager. A secret stored as bytes is not read, only a string one.

`Json` sends the signed JSON requests that aws_ssm.py also uses.
"""

import json
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

import httpx
from pydantic import SecretStr

from app.platforms import Platform, PlatformError, PlatformSettings, call, read_answer
from app.platforms.aws import sign
from app.platforms.secrets import Secrets

PLATFORM = Platform(
    name="AWS Secrets Manager",
    kind="devops",
    docs="https://docs.aws.amazon.com/secretsmanager/latest/apireference/API_GetSecretValue.html",
    tested="fake",
)


class Settings(PlatformSettings):
    aws_secrets_region: str
    aws_secrets_access_key_id: SecretStr
    aws_secrets_secret_access_key: SecretStr
    aws_secrets_session_token: SecretStr | None = None


@dataclass(frozen=True)
class Json:
    platform: str
    http: httpx.AsyncClient
    service: str
    region: str
    target: str
    key_id: SecretStr
    key: SecretStr
    session: SecretStr | None

    async def send(self, operation: str, body: dict[str, object]) -> httpx.Response:
        url = f"https://{self.service}.{self.region}.amazonaws.com/"
        content = json.dumps(body).encode()
        headers = {
            "Content-Type": "application/x-amz-json-1.1",
            "X-Amz-Target": f"{self.target}.{operation}",
        }
        headers |= sign(
            "POST",
            httpx.URL(url),
            headers,
            content,
            access_key=self.key_id.get_secret_value(),
            secret_key=self.key.get_secret_value(),
            region=self.region,
            service=self.service,
            when=datetime.now(UTC),
            session_token=self.session.get_secret_value() if self.session else None,
        )
        request = self.http.build_request("POST", url, content=content, headers=headers)
        return await call(self.platform, self.http, request)

    async def names(self, operation: str, items: str) -> list[str]:
        found: list[str] = []
        body: dict[str, object] = {}
        while True:
            response = await self.send(operation, body)
            try:
                answer: Any = response.json()
                found += [str(item["Name"]) for item in answer[items]]
                following = answer.get("NextToken")
            except (ValueError, LookupError, TypeError, AttributeError):
                raise PlatformError(
                    self.platform, response.status_code, "unexpected_answer"
                ) from None
            if not following:
                return found
            body = {"NextToken": following}


@dataclass(frozen=True)
class SecretsManager:
    api: Json

    async def read(self, name: str) -> str:
        response = await self.api.send("GetSecretValue", {"SecretId": name})
        return str(read_answer(PLATFORM.name, response, "SecretString"))

    async def names(self) -> list[str]:
        return await self.api.names("ListSecrets", "SecretList")


def connect(http: httpx.AsyncClient) -> Secrets:
    settings = Settings.read()
    return SecretsManager(
        Json(
            PLATFORM.name,
            http,
            "secretsmanager",
            settings.aws_secrets_region,
            "secretsmanager",
            settings.aws_secrets_access_key_id,
            settings.aws_secrets_secret_access_key,
            settings.aws_secrets_session_token,
        )
    )
