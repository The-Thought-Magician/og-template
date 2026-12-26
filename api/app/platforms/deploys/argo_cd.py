"""Argo CD: syncing one application to a commit, and rolling back by its history id."""

from dataclasses import dataclass
from typing import ClassVar, Literal
from urllib.parse import quote

import httpx
from pydantic import SecretStr

from app.platforms import (
    Platform,
    PlatformError,
    PlatformSettings,
    ServerAddress,
    State,
    call,
    read_answer,
    read_text,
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
        # Only the last operation is kept. Its result names the commit it synced to.
        keys = ("status", "operationState", "syncResult", "revision")
        if read_text(PLATFORM.name, response, *keys) != id:
            return Deployment(id, "unknown")
        phase = read_text(PLATFORM.name, response, "status", "operationState", "phase")
        return Deployment(id, state_of(STATES, phase))

    async def rollback(self, id: str) -> Deployment:
        """`id` is the commit to go back to. It must be in the application's history."""
        response = await self._send("GET", "")
        history = read_answer(PLATFORM.name, response, "status", "history")
        try:
            assert isinstance(history, list)
            found = [entry["id"] for entry in history if entry.get("revision") == id]
        except (AssertionError, KeyError, TypeError, AttributeError):
            raise PlatformError(PLATFORM.name, code="unexpected_answer") from None
        if not found:
            raise PlatformError(PLATFORM.name, code="not_in_history")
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
