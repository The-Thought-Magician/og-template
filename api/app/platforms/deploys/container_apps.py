"""Azure Container Apps: a new image for an app with one container.

The app's template is read first and sent back with only the image changed.
"""

from dataclasses import dataclass
from datetime import UTC, datetime
from typing import ClassVar, Literal

import httpx

from app.platforms import Platform, PlatformError, State, azure, call, read_answer, state_of
from app.platforms.deploys import Deployer, Deployment
from app.platforms.tokens import Tokens

PLATFORM = Platform(
    name="Azure Container Apps",
    kind="devops",
    docs=(
        "https://learn.microsoft.com/en-us/rest/api/resource-manager/containerapps/"
        "container-apps/update"
    ),
    tested="fake",
)
STATES: dict[str, State] = {
    "InProgress": "running",
    "Succeeded": "success",
    "Failed": "failed",
    "Canceled": "cancelled",
}


class Settings(azure.Settings):
    azure_subscription_id: str
    container_apps_resource_group: str
    container_apps_name: str


@dataclass(frozen=True)
class ContainerApps:
    takes: ClassVar[Literal["commit", "image"]] = "image"
    http: httpx.AsyncClient
    tokens: Tokens
    settings: Settings

    async def start(self, ref: str) -> Deployment:
        app = read_answer(PLATFORM.name, await self._send("GET"), "properties", "template")
        try:
            assert isinstance(app, dict)
            [container] = app["containers"]
            container["image"] = ref
            # A revision's suffix cannot be used twice.
            app.pop("revisionSuffix", None)
        except (AssertionError, LookupError, TypeError, ValueError, AttributeError):
            raise PlatformError(PLATFORM.name, code="not_one_container") from None
        await self._send("PATCH", {"properties": {"template": app}})
        return Deployment(self.settings.container_apps_name, "pending")

    async def state(self, id: str) -> Deployment:
        # Azure keeps one state for the app, so only the app's own name can be asked about.
        if id != self.settings.container_apps_name:
            return Deployment(id, "unknown")
        response = await self._send("GET")
        found = read_answer(PLATFORM.name, response, "properties", "provisioningState")
        return Deployment(id, state_of(STATES, str(found)))

    async def _send(self, method: str, body: object = None) -> httpx.Response:
        settings = self.settings
        url = (
            f"https://management.azure.com/subscriptions/{settings.azure_subscription_id}"
            f"/resourceGroups/{settings.container_apps_resource_group}"
            f"/providers/Microsoft.App/containerApps/{settings.container_apps_name}"
            "?api-version=2025-01-01"
        )
        token = await self.tokens.get(datetime.now(UTC))
        request = self.http.build_request(
            method, url, json=body, headers={"Authorization": f"Bearer {token}"}
        )
        return await call(PLATFORM.name, self.http, request)


def connect(http: httpx.AsyncClient) -> Deployer:
    settings = Settings.read()
    scope = "https://management.azure.com/.default"
    return ContainerApps(http, azure.tokens(http, settings, scope), settings)
