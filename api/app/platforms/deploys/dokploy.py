"""Dokploy: an application that runs a Docker image is given a new one and deployed.

Dokploy's deploy gives back no id, so the state is the application's.
"""

from dataclasses import dataclass
from typing import ClassVar, Literal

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
    name="Dokploy",
    kind="devops",
    docs="https://docs.dokploy.com/docs/api/application",
    tested="fake",
)
STATES: dict[str, State] = {
    "idle": "pending",
    "running": "running",
    "done": "success",
    "error": "failed",
}


class Settings(PlatformSettings):
    dokploy_url: ServerAddress
    dokploy_api_key: SecretStr
    dokploy_application_id: str
    # For a private image. Without them the registry is asked with no sign-in.
    dokploy_registry_url: str | None = None
    dokploy_registry_username: str | None = None
    dokploy_registry_password: SecretStr | None = None


@dataclass(frozen=True)
class Dokploy:
    takes: ClassVar[Literal["commit", "image"]] = "image"
    http: httpx.AsyncClient
    settings: Settings

    async def start(self, ref: str) -> Deployment:
        settings = self.settings
        application = settings.dokploy_application_id
        password = settings.dokploy_registry_password
        await self._send(
            "POST",
            "application.saveDockerProvider",
            {
                "dockerImage": ref,
                "applicationId": application,
                "username": settings.dokploy_registry_username,
                "password": password.get_secret_value() if password else None,
                "registryUrl": settings.dokploy_registry_url,
            },
        )
        await self._send("POST", "application.deploy", {"applicationId": application})
        return Deployment(application, "pending")

    async def state(self, id: str) -> Deployment:
        response = await self._send("GET", "application.one", params={"applicationId": id})
        status = read_text(PLATFORM.name, response, "applicationStatus")
        return Deployment(id, state_of(STATES, status))

    async def _send(
        self, method: str, path: str, body: object = None, params: dict[str, str] | None = None
    ) -> httpx.Response:
        request = self.http.build_request(
            method,
            f"{self.settings.dokploy_url}/api/{path}",
            json=body,
            params=params,
            headers={"x-api-key": self.settings.dokploy_api_key.get_secret_value()},
        )
        return await call(PLATFORM.name, self.http, request)


def connect(http: httpx.AsyncClient) -> Deployer:
    return Dokploy(http, Settings.read())
