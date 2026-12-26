"""Kubernetes: a new image for one container of a Deployment, through the API server.

The API has no call to go back (kubectl does that on your machine), so none is offered here.
The server's certificate must be one this machine trusts.
"""

from dataclasses import dataclass
from typing import ClassVar, Literal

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
)
from app.platforms.deploys import Deployer, Deployment

PLATFORM = Platform(
    name="Kubernetes",
    kind="devops",
    docs="https://kubernetes.io/docs/reference/kubernetes-api/workload-resources/deployment-v1/",
    tested="fake",
)


class Settings(PlatformSettings):
    kubernetes_server: ServerAddress
    kubernetes_token: SecretStr
    kubernetes_namespace: str = "default"
    kubernetes_deployment: str
    kubernetes_container: str


@dataclass(frozen=True)
class Kubernetes:
    takes: ClassVar[Literal["commit", "image"]] = "image"
    http: httpx.AsyncClient
    settings: Settings

    async def start(self, ref: str) -> Deployment:
        container = {"name": self.settings.kubernetes_container, "image": ref}
        patch = {"spec": {"template": {"spec": {"containers": [container]}}}}
        response = await self._send("PATCH", patch)
        return Deployment(read_text(PLATFORM.name, response, "metadata", "generation"), "pending")

    async def state(self, id: str) -> Deployment:
        response = await self._send("GET")
        generation = read_text(PLATFORM.name, response, "metadata", "generation")
        # A later change replaced this one, so its own state is gone.
        if generation != id:
            return Deployment(id, "unknown")
        return Deployment(id, _state(read_answer(PLATFORM.name, response), int(generation)))

    async def _send(self, method: str, body: object = None) -> httpx.Response:
        settings = self.settings
        url = (
            f"{settings.kubernetes_server}/apis/apps/v1/namespaces/{settings.kubernetes_namespace}"
            f"/deployments/{settings.kubernetes_deployment}"
        )
        headers = {"Authorization": f"Bearer {settings.kubernetes_token.get_secret_value()}"}
        if body is not None:
            headers["Content-Type"] = "application/strategic-merge-patch+json"
        request = self.http.build_request(method, url, json=body, headers=headers)
        return await call(PLATFORM.name, self.http, request)


def _state(found: object, generation: int) -> State:
    try:
        assert isinstance(found, dict)
        status = found.get("status", {})
        reasons = [condition.get("reason") for condition in status.get("conditions", [])]
        if "ProgressDeadlineExceeded" in reasons:
            return "failed"
        wanted = found.get("spec", {}).get("replicas", 1)
        names = ("replicas", "updatedReplicas", "availableReplicas")
        done = [status.get(name, 0) for name in names]
        seen = status.get("observedGeneration", 0) >= generation
    except (AssertionError, TypeError, AttributeError):
        raise PlatformError(PLATFORM.name, code="unexpected_answer") from None
    return "success" if seen and done == [wanted] * 3 else "running"


def connect(http: httpx.AsyncClient) -> Deployer:
    return Kubernetes(http, Settings.read())
