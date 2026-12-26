"""Vercel, building a commit of the GitHub repository linked to one project for production."""

from dataclasses import dataclass
from typing import ClassVar, Literal
from urllib.parse import quote

import httpx
from pydantic import SecretStr

from app.platforms import Platform, PlatformSettings, State, call, read_text, state_of
from app.platforms.deploys import Deployer, Deployment

PLATFORM = Platform(
    name="Vercel",
    kind="devops",
    docs="https://vercel.com/docs/rest-api/reference/endpoints/deployments/create-a-new-deployment",
    tested="fake",
)
API = "https://api.vercel.com"
STATES: dict[str, State] = {
    "QUEUED": "pending",
    "INITIALIZING": "running",
    "BUILDING": "running",
    "READY": "success",
    "ERROR": "failed",
    "BLOCKED": "failed",
    "CANCELED": "cancelled",
}


class Settings(PlatformSettings):
    vercel_token: SecretStr
    vercel_project: str
    vercel_git_org: str
    vercel_git_repo: str
    vercel_git_branch: str = "main"


@dataclass(frozen=True)
class Vercel:
    takes: ClassVar[Literal["commit", "image"]] = "commit"
    http: httpx.AsyncClient
    settings: Settings

    async def start(self, ref: str) -> Deployment:
        settings = self.settings
        source = {
            "type": "github",
            "org": settings.vercel_git_org,
            "repo": settings.vercel_git_repo,
            "ref": settings.vercel_git_branch,
            "sha": ref,
        }
        body = {
            "name": settings.vercel_project,
            "project": settings.vercel_project,
            "target": "production",
            "gitSource": source,
        }
        response = await self._send("POST", f"{API}/v13/deployments", body)
        return self._read(response)

    async def state(self, id: str) -> Deployment:
        url = f"{API}/v13/deployments/{quote(id, safe='')}"
        return self._read(await self._send("GET", url))

    async def rollback(self, id: str) -> Deployment:
        project = quote(self.settings.vercel_project, safe="")
        url = f"{API}/v1/projects/{project}/rollback/{quote(id, safe='')}"
        await self._send("POST", url)
        # The answer is empty, and the move of the addresses goes on after it.
        return Deployment(id, "pending")

    async def _send(self, method: str, url: str, body: object = None) -> httpx.Response:
        token = self.settings.vercel_token.get_secret_value()
        request = self.http.build_request(
            method, url, json=body, headers={"Authorization": f"Bearer {token}"}
        )
        return await call(PLATFORM.name, self.http, request)

    def _read(self, response: httpx.Response) -> Deployment:
        found = read_text(PLATFORM.name, response, "id")
        state = read_text(PLATFORM.name, response, "readyState")
        return Deployment(found, state_of(STATES, state))


def connect(http: httpx.AsyncClient) -> Deployer:
    return Vercel(http, Settings.read())
