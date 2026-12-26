"""Fly.io: a new image for one Machine. Its config is read first and sent back with the image."""

from dataclasses import dataclass
from typing import ClassVar, Literal
from urllib.parse import quote

import httpx
from pydantic import SecretStr

from app.platforms import (
    Platform,
    PlatformError,
    PlatformSettings,
    State,
    call,
    read_answer,
    read_text,
    state_of,
)
from app.platforms.deploys import Deployer, Deployment

PLATFORM = Platform(
    name="Fly.io",
    kind="devops",
    docs="https://fly.io/docs/machines/api/machines-resource/",
    tested="fake",
)
STATES: dict[str, State] = {
    "creating": "running",
    "created": "running",
    "starting": "running",
    "restarting": "running",
    "updating": "running",
    "replacing": "running",
    "started": "success",
    "failed": "failed",
}


class Settings(PlatformSettings):
    fly_api_token: SecretStr
    fly_app: str
    fly_machine_id: str


@dataclass(frozen=True)
class Fly:
    takes: ClassVar[Literal["commit", "image"]] = "image"
    http: httpx.AsyncClient
    settings: Settings

    async def start(self, ref: str) -> Deployment:
        config = read_answer(PLATFORM.name, await self._send("GET"), "config")
        if not isinstance(config, dict):
            raise PlatformError(PLATFORM.name, code="unexpected_answer")
        response = await self._send("POST", {"config": {**config, "image": ref}})
        # Each change of a Machine makes a new version of it, named by instance_id.
        return Deployment(read_text(PLATFORM.name, response, "instance_id"), "pending")

    async def state(self, id: str) -> Deployment:
        response = await self._send("GET")
        if read_text(PLATFORM.name, response, "instance_id") != id:
            return Deployment(id, "unknown")
        return Deployment(id, state_of(STATES, read_text(PLATFORM.name, response, "state")))

    async def _send(self, method: str, body: object = None) -> httpx.Response:
        app = quote(self.settings.fly_app, safe="")
        machine = quote(self.settings.fly_machine_id, safe="")
        token = self.settings.fly_api_token.get_secret_value()
        request = self.http.build_request(
            method,
            f"https://api.machines.dev/v1/apps/{app}/machines/{machine}",
            json=body,
            headers={"Authorization": f"Bearer {token}"},
        )
        return await call(PLATFORM.name, self.http, request)


def connect(http: httpx.AsyncClient) -> Deployer:
    return Fly(http, Settings.read())
