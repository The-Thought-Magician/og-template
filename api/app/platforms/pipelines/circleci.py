"""CircleCI: a new pipeline for a branch. Its state is that of its workflows."""

from dataclasses import dataclass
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
from app.platforms.pipelines import Ci, Run

PLATFORM = Platform(
    name="CircleCI",
    kind="devops",
    docs="https://circleci.com/docs/api/v2/",
    tested="fake",
)
STATES: dict[str, State] = {
    "success": "success",
    "running": "running",
    "failing": "running",
    "on_hold": "pending",
    "not_run": "cancelled",
    "failed": "failed",
    "error": "failed",
    "unauthorized": "failed",
    "canceled": "cancelled",
}


class Settings(PlatformSettings):
    circleci_token: SecretStr
    # Such as gh/my-org/my-repo.
    circleci_project_slug: str


@dataclass(frozen=True)
class CircleCi:
    http: httpx.AsyncClient
    settings: Settings

    async def start(self, branch: str) -> Run:
        path = f"project/{self.settings.circleci_project_slug}/pipeline"
        response = await self._send("POST", path, {"branch": branch})
        return Run(read_text(PLATFORM.name, response, "id"), "pending")

    async def state(self, id: str) -> Run:
        response = await self._send("GET", f"pipeline/{quote(id, safe='')}/workflow")
        items = read_answer(PLATFORM.name, response, "items")
        if not isinstance(items, list):
            raise PlatformError(PLATFORM.name, response.status_code, "unexpected_answer")
        found: list[State] = [
            state_of(STATES, read_text(PLATFORM.name, response, "items", number, "status"))
            for number in range(len(items))
        ]
        # The worst of its workflows. A pipeline just made has none yet.
        order: tuple[State, ...] = ("failed", "cancelled", "running", "pending", "unknown")
        worst: State = "success" if found else "pending"
        worst = next((state for state in order if state in found), worst)
        return Run(id, worst)

    async def _send(self, method: str, path: str, body: object = None) -> httpx.Response:
        request = self.http.build_request(
            method,
            f"https://circleci.com/api/v2/{path}",
            json=body,
            headers={"Circle-Token": self.settings.circleci_token.get_secret_value()},
        )
        return await call(PLATFORM.name, self.http, request)


def connect(http: httpx.AsyncClient) -> Ci:
    return CircleCi(http, Settings.read())
