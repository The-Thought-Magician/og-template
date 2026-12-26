"""Google Artifact Registry: the tags of one image, named as a package of the repository."""

from dataclasses import dataclass
from datetime import UTC, datetime
from urllib.parse import quote

import httpx

from app.platforms import Platform, call, gcp, read_answer
from app.platforms.registries import Registry, names
from app.platforms.tokens import Tokens

PLATFORM = Platform(
    name="Google Artifact Registry",
    kind="devops",
    docs="https://artifactregistry.googleapis.com/$discovery/rest?version=v1",
    tested="fake",
)
SCOPE = "https://www.googleapis.com/auth/cloud-platform"


class Settings(gcp.Settings):
    artifact_registry_project: str
    artifact_registry_location: str
    artifact_registry_repository: str


@dataclass(frozen=True)
class ArtifactRegistry:
    http: httpx.AsyncClient
    settings: Settings
    tokens: Tokens

    async def tags(self, repository: str) -> list[str]:
        settings = self.settings
        url = (
            "https://artifactregistry.googleapis.com/v1"
            f"/projects/{settings.artifact_registry_project}"
            f"/locations/{settings.artifact_registry_location}"
            f"/repositories/{settings.artifact_registry_repository}"
            f"/packages/{quote(repository, safe='')}/tags?pageSize=100"
        )
        token = await self.tokens.get(datetime.now(UTC))
        headers = {"Authorization": f"Bearer {token}"}
        request = self.http.build_request("GET", url, headers=headers)
        response = await call(PLATFORM.name, self.http, request)
        found = read_answer(PLATFORM.name, response)
        # An image with no tags has no list at all.
        listed = found.get("tags", []) if isinstance(found, dict) else found
        return [name.rpartition("/")[2] for name in names(PLATFORM.name, listed, "name")]


def connect(http: httpx.AsyncClient) -> Registry:
    settings = Settings.read()
    return ArtifactRegistry(http, settings, gcp.tokens(http, settings, SCOPE))
