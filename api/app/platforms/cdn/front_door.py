"""Azure Front Door: purging paths of one endpoint."""

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, datetime

import httpx

from app.platforms import Platform, azure, call
from app.platforms.cdn import Purger, path_of
from app.platforms.tokens import Tokens

PLATFORM = Platform(
    name="Azure Front Door",
    kind="devops",
    docs="https://learn.microsoft.com/en-us/rest/api/frontdoor/azurefrontdoorstandardpremium/afd-endpoints/purge-content",
    tested="fake",
)


class Settings(azure.Settings):
    azure_subscription_id: str
    front_door_resource_group: str
    front_door_profile: str
    front_door_endpoint: str


@dataclass(frozen=True)
class FrontDoor:
    http: httpx.AsyncClient
    settings: Settings
    tokens: Tokens

    async def purge(self, urls: Sequence[str]) -> None:
        settings = self.settings
        url = (
            f"https://management.azure.com/subscriptions/{settings.azure_subscription_id}"
            f"/resourceGroups/{settings.front_door_resource_group}"
            f"/providers/Microsoft.Cdn/profiles/{settings.front_door_profile}"
            f"/afdEndpoints/{settings.front_door_endpoint}/purge?api-version=2026-10-01"
        )
        body = {
            "contentPaths": [path_of(one) for one in urls],
            "domains": sorted({httpx.URL(one).host for one in urls}),
        }
        headers = {"Authorization": f"Bearer {await self.tokens.get(datetime.now(UTC))}"}
        request = self.http.build_request("POST", url, json=body, headers=headers)
        await call(PLATFORM.name, self.http, request)


def connect(http: httpx.AsyncClient) -> Purger:
    settings = Settings.read()
    scope = "https://management.azure.com/.default"
    return FrontDoor(http, settings, azure.tokens(http, settings, scope))
