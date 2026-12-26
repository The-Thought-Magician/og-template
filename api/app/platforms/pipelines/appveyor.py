"""AppVeyor: a build of a branch's latest commit. A build is found by its version."""

from dataclasses import dataclass
from urllib.parse import quote

import httpx
from pydantic import SecretStr

from app.platforms import Platform, PlatformSettings, State, call, read_text, state_of
from app.platforms.pipelines import Ci, Run

PLATFORM = Platform(
    name="AppVeyor",
    kind="devops",
    docs="https://www.appveyor.com/docs/api/projects-builds/",
    tested="fake",
)
STATES: dict[str, State] = {
    "queued": "pending",
    "running": "running",
    "success": "success",
    "failed": "failed",
    "cancelled": "cancelled",
}


class Settings(PlatformSettings):
    appveyor_token: SecretStr
    appveyor_account: str
    appveyor_project: str


@dataclass(frozen=True)
class AppVeyor:
    http: httpx.AsyncClient
    settings: Settings

    async def start(self, branch: str) -> Run:
        body = {
            "accountName": self.settings.appveyor_account,
            "projectSlug": self.settings.appveyor_project,
            "branch": branch,
        }
        response = await self._send("POST", "builds", body)
        return Run(read_text(PLATFORM.name, response, "version"), "pending")

    async def state(self, id: str) -> Run:
        settings = self.settings
        project = f"{settings.appveyor_account}/{settings.appveyor_project}"
        response = await self._send("GET", f"projects/{project}/build/{quote(id, safe='')}")
        status = read_text(PLATFORM.name, response, "build", "status")
        return Run(id, state_of(STATES, status))

    async def _send(self, method: str, path: str, body: object = None) -> httpx.Response:
        request = self.http.build_request(
            method,
            f"https://ci.appveyor.com/api/{path}",
            json=body,
            headers={"Authorization": f"Bearer {self.settings.appveyor_token.get_secret_value()}"},
        )
        return await call(PLATFORM.name, self.http, request)


def connect(http: httpx.AsyncClient) -> Ci:
    return AppVeyor(http, Settings.read())
