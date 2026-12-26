"""Buildkite: a new build of a branch's latest commit."""

from dataclasses import dataclass
from urllib.parse import quote

import httpx
from pydantic import SecretStr

from app.platforms import Platform, PlatformSettings, State, call, read_text, state_of
from app.platforms.pipelines import Ci, Run

PLATFORM = Platform(
    name="Buildkite",
    kind="devops",
    docs="https://buildkite.com/docs/apis/rest-api/builds",
    tested="fake",
)
STATES: dict[str, State] = {
    "creating": "pending",
    "scheduled": "pending",
    "blocked": "pending",
    "running": "running",
    "failing": "running",
    "canceling": "running",
    "passed": "success",
    "failed": "failed",
    "canceled": "cancelled",
    "skipped": "cancelled",
    "not_run": "cancelled",
}


class Settings(PlatformSettings):
    buildkite_token: SecretStr
    buildkite_organization: str
    buildkite_pipeline: str


@dataclass(frozen=True)
class Buildkite:
    http: httpx.AsyncClient
    settings: Settings

    async def start(self, branch: str) -> Run:
        return self._read(await self._send("POST", "builds", {"commit": "HEAD", "branch": branch}))

    async def state(self, id: str) -> Run:
        return self._read(await self._send("GET", f"builds/{quote(id, safe='')}"))

    async def _send(self, method: str, path: str, body: object = None) -> httpx.Response:
        settings = self.settings
        request = self.http.build_request(
            method,
            f"https://api.buildkite.com/v2/organizations/{settings.buildkite_organization}"
            f"/pipelines/{settings.buildkite_pipeline}/{path}",
            json=body,
            headers={"Authorization": f"Bearer {settings.buildkite_token.get_secret_value()}"},
        )
        return await call(PLATFORM.name, self.http, request)

    def _read(self, response: httpx.Response) -> Run:
        # A build is found by its number, not its id.
        number = read_text(PLATFORM.name, response, "number")
        return Run(number, state_of(STATES, read_text(PLATFORM.name, response, "state")))


def connect(http: httpx.AsyncClient) -> Ci:
    return Buildkite(http, Settings.read())
