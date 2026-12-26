"""Google Cloud Run: a new image for a service with one container.

The service is read first and sent back with only the image changed, so its other settings stay.
A deploy is known by its operation.
"""

from dataclasses import dataclass
from datetime import UTC, datetime
from typing import ClassVar, Literal, cast

import httpx

from app.platforms import Platform, PlatformError, call, gcp, read_answer, read_text
from app.platforms.deploys import Deployer, Deployment
from app.platforms.tokens import Tokens

PLATFORM = Platform(
    name="Google Cloud Run",
    kind="devops",
    docs="https://cloud.google.com/run/docs/reference/rest/v2/projects.locations.services/patch",
    tested="fake",
)
SCOPE = "https://www.googleapis.com/auth/cloud-platform"
API = "https://run.googleapis.com/v2"


class Settings(gcp.Settings):
    cloud_run_project: str
    cloud_run_region: str
    cloud_run_service: str


@dataclass(frozen=True)
class CloudRun:
    takes: ClassVar[Literal["commit", "image"]] = "image"
    http: httpx.AsyncClient
    tokens: Tokens
    settings: Settings

    @property
    def parent(self) -> str:
        settings = self.settings
        return f"projects/{settings.cloud_run_project}/locations/{settings.cloud_run_region}"

    async def start(self, ref: str) -> Deployment:
        url = f"{API}/{self.parent}/services/{self.settings.cloud_run_service}"
        response = await self._send("GET", url)
        service = read_answer(PLATFORM.name, response)
        try:
            assert isinstance(service, dict)
            [container] = service["template"]["containers"]
            container["image"] = ref
            # A revision's name cannot be used twice.
            service["template"].pop("revision", None)
        except (AssertionError, LookupError, TypeError, ValueError, AttributeError):
            raise PlatformError(PLATFORM.name, code="not_one_container") from None
        # An earlier rollback leaves the traffic on an old revision.
        service["traffic"] = [{"type": "TRAFFIC_TARGET_ALLOCATION_TYPE_LATEST", "percent": 100}]
        return self._read(await self._send("PATCH", url, service))

    async def state(self, id: str) -> Deployment:
        return self._read(await self._operation(id))

    async def rollback(self, id: str) -> Deployment:
        done = await self._operation(id)
        revision = read_text(PLATFORM.name, done, "response", "latestCreatedRevision")
        traffic = {
            "type": "TRAFFIC_TARGET_ALLOCATION_TYPE_REVISION",
            "revision": revision.rpartition("/")[2],
            "percent": 100,
        }
        url = f"{API}/{self.parent}/services/{self.settings.cloud_run_service}?updateMask=traffic"
        return self._read(await self._send("PATCH", url, {"traffic": [traffic]}))

    async def _operation(self, id: str) -> httpx.Response:
        # The id is a full resource name. It must be one of this project's operations.
        if not id.startswith(f"{self.parent}/operations/") or ".." in id or "?" in id:
            raise PlatformError(PLATFORM.name, code="not_an_operation_of_this_project")
        return await self._send("GET", f"{API}/{id}")

    async def _send(self, method: str, url: str, body: object = None) -> httpx.Response:
        token = await self.tokens.get(datetime.now(UTC))
        request = self.http.build_request(
            method, url, json=body, headers={"Authorization": f"Bearer {token}"}
        )
        return await call(PLATFORM.name, self.http, request)

    def _read(self, response: httpx.Response) -> Deployment:
        name = read_text(PLATFORM.name, response, "name")
        # Only an object has a name, so the answer is one.
        operation = cast(dict[str, object], read_answer(PLATFORM.name, response))
        if "error" in operation:
            return Deployment(name, "failed")
        return Deployment(name, "success" if operation.get("done") else "running")


def connect(http: httpx.AsyncClient) -> Deployer:
    settings = Settings.read()
    return CloudRun(http, gcp.tokens(http, settings, SCOPE), settings)
