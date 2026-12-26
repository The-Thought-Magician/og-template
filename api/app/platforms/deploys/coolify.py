"""Coolify: an application is set to the commit, then deployed."""

from dataclasses import dataclass
from typing import ClassVar, Literal
from urllib.parse import quote

import httpx
from pydantic import SecretStr

from app.platforms import (
    Platform,
    PlatformSettings,
    ServerAddress,
    State,
    call,
    read_text,
    state_of,
)
from app.platforms.deploys import Deployer, Deployment

PLATFORM = Platform(
    name="Coolify",
    kind="devops",
    docs="https://github.com/coollabsio/coolify/blob/main/openapi.json",
    tested="fake",
)
STATES: dict[str, State] = {
    "queued": "pending",
    "in_progress": "running",
    "finished": "success",
    "failed": "failed",
    "cancelled-by-user": "cancelled",
    "skipped": "cancelled",
}


class Settings(PlatformSettings):
    coolify_url: ServerAddress
    coolify_token: SecretStr
    coolify_application_uuid: str


@dataclass(frozen=True)
class Coolify:
    takes: ClassVar[Literal["commit", "image"]] = "commit"
    http: httpx.AsyncClient
    settings: Settings

    async def start(self, ref: str) -> Deployment:
        uuid = self.settings.coolify_application_uuid
        await self._send("PATCH", f"applications/{quote(uuid, safe='')}", {"git_commit_sha": ref})
        response = await self._send("POST", "deploy", params={"uuid": uuid})
        found = read_text(PLATFORM.name, response, "deployments", 0, "deployment_uuid")
        return Deployment(found, "pending")

    async def state(self, id: str) -> Deployment:
        response = await self._send("GET", f"deployments/{quote(id, safe='')}")
        status = read_text(PLATFORM.name, response, "status")
        return Deployment(id, state_of(STATES, status))

    async def _send(
        self, method: str, path: str, body: object = None, params: dict[str, str] | None = None
    ) -> httpx.Response:
        token = self.settings.coolify_token.get_secret_value()
        request = self.http.build_request(
            method,
            f"{self.settings.coolify_url}/api/v1/{path}",
            json=body,
            params=params,
            headers={"Authorization": f"Bearer {token}"},
        )
        return await call(PLATFORM.name, self.http, request)


def connect(http: httpx.AsyncClient) -> Deployer:
    return Coolify(http, Settings.read())
