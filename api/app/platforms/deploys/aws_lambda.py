"""AWS Lambda: a new container image for one function."""

import json
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import ClassVar, Literal
from urllib.parse import quote

import httpx
from pydantic import SecretStr

from app.platforms import Platform, PlatformSettings, State, call, read_text, state_of
from app.platforms.aws import sign
from app.platforms.deploys import Deployer, Deployment

PLATFORM = Platform(
    name="AWS Lambda",
    kind="devops",
    docs="https://docs.aws.amazon.com/lambda/latest/api/API_UpdateFunctionCode.html",
    tested="fake",
)
STATES: dict[str, State] = {"InProgress": "running", "Successful": "success", "Failed": "failed"}


class Settings(PlatformSettings):
    lambda_region: str
    lambda_function: str
    lambda_access_key_id: SecretStr
    lambda_secret_access_key: SecretStr
    lambda_session_token: SecretStr | None = None


@dataclass(frozen=True)
class Lambda:
    takes: ClassVar[Literal["commit", "image"]] = "image"
    http: httpx.AsyncClient
    settings: Settings

    async def start(self, ref: str) -> Deployment:
        response = await self._send("PUT", "code", {"ImageUri": ref})
        # Lambda keeps one state for the function, so its revision names this change.
        return Deployment(read_text(PLATFORM.name, response, "RevisionId"), "pending")

    async def state(self, id: str) -> Deployment:
        response = await self._send("GET", "configuration")
        if read_text(PLATFORM.name, response, "RevisionId") != id:
            return Deployment(id, "unknown")
        found = read_text(PLATFORM.name, response, "LastUpdateStatus")
        return Deployment(id, state_of(STATES, found))

    async def _send(
        self, method: str, what: str, body: dict[str, object] | None = None
    ) -> httpx.Response:
        settings = self.settings
        function = quote(settings.lambda_function, safe="")
        url = (
            f"https://lambda.{settings.lambda_region}.amazonaws.com"
            f"/2015-03-31/functions/{function}/{what}"
        )
        content = b"" if body is None else json.dumps(body).encode()
        headers = {} if body is None else {"Content-Type": "application/json"}
        session = settings.lambda_session_token
        headers |= sign(
            method,
            httpx.URL(url),
            headers,
            content,
            access_key=settings.lambda_access_key_id.get_secret_value(),
            secret_key=settings.lambda_secret_access_key.get_secret_value(),
            region=settings.lambda_region,
            service="lambda",
            when=datetime.now(UTC),
            session_token=session.get_secret_value() if session else None,
        )
        request = self.http.build_request(method, url, content=content, headers=headers)
        return await call(PLATFORM.name, self.http, request)


def connect(http: httpx.AsyncClient) -> Deployer:
    return Lambda(http, Settings.read())
