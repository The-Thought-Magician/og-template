"""Argo CD: syncing one application to a commit, and rolling back by its history id."""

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
    read_answer,
    state_of,
)
from app.platforms.deploys import Deployer, Deployment

PLATFORM = Platform(
    name="Argo CD",
    kind="devops",
    docs="https://github.com/argoproj/argo-cd/blob/master/assets/swagger.json",
    tested="fake",
)
STATES: dict[str, State] = {
    "Running": "running",
    "Terminating": "running",
    "Succeeded": "success",
    "Failed": "failed",
    "Error": "failed",
}


class Settings(PlatformSettings):
    argocd_server: ServerAddress
    argocd_token: SecretStr
    argocd_application: str


@dataclass(frozen=True)
class ArgoCd:
    takes: ClassVar[Literal["commit", "image"]] = "commit"
    http: httpx.AsyncClient
    settings: Settings

    async def start(self, ref: str) -> Deployment:
        await self._send("POST", "/sync", {"revision": ref})
        return Deployment(ref, "pending")

    async def state(self, id: str) -> Deployment:
        response = await self._send("GET", "")
        operation = read_answer(PLATFORM.name, response, "status", "operationState")
        # Only the last operation is kept. It names the commit it synced to.
        revision = read_answer(PLATFORM.name, response, "status", "sync", "revision")
        if revision != id or not isinstance(operation, dict):
            return Deployment(id, "unknown")
        return Deployment(id, state_of(STATES, str(operation.get("phase"))))

    async def rollback(self, id: str) -> Deployment:
        """`id` is the commit to go back to. It must be in the application's history."""
        response = await self._send("GET", "")
        history = read_answer(PLATFORM.name, response, "status", "history")
        assert isinstance(history, list)
        found = [entry["id"] for entry in history if entry.get("revision") == id]
        if not found:
            return Deployment(id, "unknown")
        await self._send("POST", "/rollback", {"id": found[-1]})
        return Deployment(id, "pending")

    async def _send(self, method: str, path: str, body: object = None) -> httpx.Response:
        name = quote(self.settings.argocd_application, safe="")
        url = f"{self.settings.argocd_server}/api/v1/applications/{name}{path}"
        token = self.settings.argocd_token.get_secret_value()
        request = self.http.build_request(
            method, url, json=body, headers={"Authorization": f"Bearer {token}"}
        )
        return await call(PLATFORM.name, self.http, request)


def connect(http: httpx.AsyncClient) -> Deployer:
    return ArgoCd(http, Settings.read())
