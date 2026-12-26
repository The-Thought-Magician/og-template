"""Render, deploying a commit of one service."""

from dataclasses import dataclass
from typing import ClassVar, Literal
from urllib.parse import quote

import httpx
from pydantic import SecretStr

from app.platforms import Platform, PlatformSettings, State, call, read_text, state_of
from app.platforms.deploys import Deployer, Deployment

PLATFORM = Platform(
    name="Render",
    kind="devops",
    docs="https://api-docs.render.com/reference/create-deploy",
    tested="fake",
)
STATES: dict[str, State] = {
    "created": "pending",
    "queued": "pending",
    "build_in_progress": "running",
    "update_in_progress": "running",
    "pre_deploy_in_progress": "running",
    "live": "success",
    "deactivated": "success",
    "build_failed": "failed",
    "update_failed": "failed",
    "pre_deploy_failed": "failed",
    "canceled": "cancelled",
}


class Settings(PlatformSettings):
    render_api_key: SecretStr
    render_service_id: str


@dataclass(frozen=True)
class Render:
    takes: ClassVar[Literal["commit", "image"]] = "commit"
    http: httpx.AsyncClient
    settings: Settings

    async def start(self, ref: str) -> Deployment:
        return await self._send("POST", "deploys", {"commitId": ref})

    async def state(self, id: str) -> Deployment:
        return await self._send("GET", f"deploys/{quote(id, safe='')}")

    async def rollback(self, id: str) -> Deployment:
        return await self._send("POST", "rollback", {"deployId": id})

    async def _send(self, method: str, path: str, body: object = None) -> Deployment:
        service = quote(self.settings.render_service_id, safe="")
        request = self.http.build_request(
            method,
            f"https://api.render.com/v1/services/{service}/{path}",
            json=body,
            headers={"Authorization": f"Bearer {self.settings.render_api_key.get_secret_value()}"},
        )
        response = await call(PLATFORM.name, self.http, request)
        found = read_text(PLATFORM.name, response, "id")
        return Deployment(found, state_of(STATES, read_text(PLATFORM.name, response, "status")))


def connect(http: httpx.AsyncClient) -> Deployer:
    return Render(http, Settings.read())
