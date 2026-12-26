"""Google Cloud CDN: an invalidation on the load balancer's URL map, one path at a time."""

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, datetime

import httpx

from app.platforms import Platform, call, gcp
from app.platforms.cdn import Purger, path_of
from app.platforms.tokens import Tokens

PLATFORM = Platform(
    name="Google Cloud CDN",
    kind="devops",
    docs="https://compute.googleapis.com/$discovery/rest?version=v1",
    tested="fake",
)
SCOPE = "https://www.googleapis.com/auth/cloud-platform"


class Settings(gcp.Settings):
    google_cdn_project: str
    google_cdn_url_map: str


@dataclass(frozen=True)
class GoogleCdn:
    http: httpx.AsyncClient
    settings: Settings
    tokens: Tokens

    async def purge(self, urls: Sequence[str]) -> None:
        url = (
            "https://compute.googleapis.com/compute/v1/projects/"
            f"{self.settings.google_cdn_project}/global/urlMaps/"
            f"{self.settings.google_cdn_url_map}/invalidateCache"
        )
        headers = {"Authorization": f"Bearer {await self.tokens.get(datetime.now(UTC))}"}
        for one in urls:
            body = {"host": httpx.URL(one).host, "path": path_of(one)}
            request = self.http.build_request("POST", url, json=body, headers=headers)
            await call(PLATFORM.name, self.http, request)


def connect(http: httpx.AsyncClient) -> Purger:
    settings = Settings.read()
    return GoogleCdn(http, settings, gcp.tokens(http, settings, SCOPE))
