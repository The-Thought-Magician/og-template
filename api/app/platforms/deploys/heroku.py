"""Heroku, building a commit from a tarball of its source that Heroku can download."""

from dataclasses import dataclass
from typing import ClassVar, Literal
from urllib.parse import quote

import httpx
from pydantic import SecretStr

from app.platforms import Platform, PlatformSettings, State, call, read_text, state_of
from app.platforms.deploys import Deployer, Deployment

PLATFORM = Platform(
    name="Heroku",
    kind="devops",
    docs="https://devcenter.heroku.com/articles/platform-api-reference#build-create",
    tested="fake",
)
STATES: dict[str, State] = {"pending": "running", "succeeded": "success", "failed": "failed"}


class Settings(PlatformSettings):
    heroku_api_key: SecretStr
    heroku_app: str
    # Where the source of a commit is, with {commit} in place of it.
    heroku_source_url: str


@dataclass(frozen=True)
class Heroku:
    takes: ClassVar[Literal["commit", "image"]] = "commit"
    http: httpx.AsyncClient
    settings: Settings

    async def start(self, ref: str) -> Deployment:
        url = self.settings.heroku_source_url.replace("{commit}", quote(ref, safe=""))
        body = {"source_blob": {"url": url, "version": ref}}
        return self._read(await self._send("POST", "builds", body))

    async def state(self, id: str) -> Deployment:
        return self._read(await self._send("GET", f"builds/{quote(id, safe='')}"))

    async def rollback(self, id: str) -> Deployment:
        # A rollback is a new release made from the release of that build.
        build = await self._send("GET", f"builds/{quote(id, safe='')}")
        release = read_text(PLATFORM.name, build, "release", "id")
        response = await self._send("POST", "releases", {"release": release})
        status = read_text(PLATFORM.name, response, "status")
        return Deployment(id, state_of(STATES, status))

    async def _send(self, method: str, path: str, body: object = None) -> httpx.Response:
        app = quote(self.settings.heroku_app, safe="")
        headers = {
            "Accept": "application/vnd.heroku+json; version=3",
            "Authorization": f"Bearer {self.settings.heroku_api_key.get_secret_value()}",
        }
        url = f"https://api.heroku.com/apps/{app}/{path}"
        request = self.http.build_request(method, url, json=body, headers=headers)
        return await call(PLATFORM.name, self.http, request)

    def _read(self, response: httpx.Response) -> Deployment:
        found = read_text(PLATFORM.name, response, "id")
        state = read_text(PLATFORM.name, response, "status")
        return Deployment(found, state_of(STATES, state))


def connect(http: httpx.AsyncClient) -> Deployer:
    return Heroku(http, Settings.read())
