"""Azure Repos, with a personal access token."""

from dataclasses import dataclass
from urllib.parse import quote

import httpx
from pydantic import SecretStr

from app.platforms import Platform, PlatformSettings, basic, call, read_text
from app.platforms.repositories import Repository

PLATFORM = Platform(
    name="Azure Repos",
    kind="devops",
    docs="https://learn.microsoft.com/en-us/rest/api/azure/devops/git/commits/get-commits",
    tested="fake",
)


class Settings(PlatformSettings):
    azure_repos_token: SecretStr
    azure_repos_organization: str
    azure_repos_project: str
    azure_repos_repository: str


@dataclass(frozen=True)
class AzureRepos:
    http: httpx.AsyncClient
    settings: Settings

    async def latest_commit(self, branch: str) -> str:
        url = (
            f"https://dev.azure.com/{self.settings.azure_repos_organization}"
            f"/{quote(self.settings.azure_repos_project, safe='')}/_apis/git/repositories"
            f"/{quote(self.settings.azure_repos_repository, safe='')}/commits"
            f"?searchCriteria.itemVersion.version={quote(branch, safe='')}"
            "&searchCriteria.$top=1&api-version=7.1"
        )
        headers = {"Authorization": basic("", self.settings.azure_repos_token.get_secret_value())}
        request = self.http.build_request("GET", url, headers=headers)
        response = await call(PLATFORM.name, self.http, request)
        return read_text(PLATFORM.name, response, "value", 0, "commitId")


def connect(http: httpx.AsyncClient) -> Repository:
    return AzureRepos(http, Settings.read())
