"""Koyeb: redeploying one service at a commit."""

from dataclasses import dataclass
from typing import ClassVar, Literal
from urllib.parse import quote

import httpx
from pydantic import SecretStr

from app.platforms import Platform, PlatformSettings, State, call, read_text, state_of
from app.platforms.deploys import Deployer, Deployment

PLATFORM = Platform(
    name="Koyeb",
    kind="devops",
    docs="https://github.com/koyeb/koyeb-api-client-go/blob/master/api/v1/koyeb/api/openapi.yaml",
    tested="fake",
)
STATES: dict[str, State] = {
    "PENDING": "pending",
    "PROVISIONING": "running",
    "SCHEDULED": "running",
    "ALLOCATING": "running",
    "STARTING": "running",
    "HEALTHY": "success",
    "SLEEPING": "success",
    "DEGRADED": "failed",
    "UNHEALTHY": "failed",
    "ERRORING": "failed",
    "ERROR": "failed",
    "CANCELING": "cancelled",
    "CANCELED": "cancelled",
}


class Settings(PlatformSettings):
    koyeb_token: SecretStr
    koyeb_service_id: str


@dataclass(frozen=True)
class Koyeb:
    takes: ClassVar[Literal["commit", "image"]] = "commit"
    http: httpx.AsyncClient
    settings: Settings

    async def start(self, ref: str) -> Deployment:
        service = quote(self.settings.koyeb_service_id, safe="")
        return await self._send("POST", f"services/{service}/redeploy", {"sha": ref})

    async def state(self, id: str) -> Deployment:
        return await self._send("GET", f"deployments/{quote(id, safe='')}")

    async def _send(self, method: str, path: str, body: object = None) -> Deployment:
        token = self.settings.koyeb_token.get_secret_value()
        request = self.http.build_request(
            method,
            f"https://app.koyeb.com/v1/{path}",
            json=body,
            headers={"Authorization": f"Bearer {token}"},
        )
        response = await call(PLATFORM.name, self.http, request)
        found = read_text(PLATFORM.name, response, "deployment", "id")
        status = read_text(PLATFORM.name, response, "deployment", "status")
        return Deployment(found, state_of(STATES, status))


def connect(http: httpx.AsyncClient) -> Deployer:
    return Koyeb(http, Settings.read())
