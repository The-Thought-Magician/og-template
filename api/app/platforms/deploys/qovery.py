"""Qovery: deploying a commit of one application."""

from dataclasses import dataclass
from typing import ClassVar, Literal
from urllib.parse import quote

import httpx
from pydantic import SecretStr

from app.platforms import Platform, PlatformSettings, State, call, read_text, state_of
from app.platforms.deploys import Deployer, Deployment

PLATFORM = Platform(
    name="Qovery",
    kind="devops",
    docs="https://github.com/Qovery/qovery-openapi-spec",
    tested="fake",
)
STATES: dict[str, State] = {
    "QUEUED": "pending",
    "DEPLOYMENT_QUEUED": "pending",
    "BUILDING": "running",
    "DEPLOYING": "running",
    "EXECUTING": "running",
    "DEPLOYED": "success",
    "BUILD_ERROR": "failed",
    "DEPLOYMENT_ERROR": "failed",
    "CANCELING": "cancelled",
    "CANCELED": "cancelled",
}


class Settings(PlatformSettings):
    qovery_api_token: SecretStr
    qovery_application_id: str


@dataclass(frozen=True)
class Qovery:
    takes: ClassVar[Literal["commit", "image"]] = "commit"
    http: httpx.AsyncClient
    settings: Settings

    async def start(self, ref: str) -> Deployment:
        response = await self._send("POST", "deploy", {"git_commit_id": ref})
        request_id = read_text(PLATFORM.name, response, "deployment_request_id")
        return Deployment(request_id, "pending")

    async def state(self, id: str) -> Deployment:
        response = await self._send("GET", "status")
        # The status is the application's, and names the request it comes from.
        if read_text(PLATFORM.name, response, "deployment_request_id") != id:
            return Deployment(id, "unknown")
        return Deployment(id, state_of(STATES, read_text(PLATFORM.name, response, "state")))

    async def _send(self, method: str, path: str, body: object = None) -> httpx.Response:
        application = quote(self.settings.qovery_application_id, safe="")
        token = self.settings.qovery_api_token.get_secret_value()
        request = self.http.build_request(
            method,
            f"https://api.qovery.com/application/{application}/{path}",
            json=body,
            headers={"Authorization": f"Token {token}"},
        )
        return await call(PLATFORM.name, self.http, request)


def connect(http: httpx.AsyncClient) -> Deployer:
    return Qovery(http, Settings.read())
