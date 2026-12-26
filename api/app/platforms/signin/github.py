"""GitHub sign-in with the OAuth web flow and PKCE (S256).

Sources: https://docs.github.com/en/apps/oauth-apps/building-oauth-apps/authorizing-oauth-apps
(authorize, token exchange), https://docs.github.com/en/rest/users/emails (GET /user/emails),
and https://docs.github.com/en/rest/users/users (GET /user, numeric id).
"""

from typing import Any
from urllib.parse import urlencode

import httpx
from pydantic import BaseModel, TypeAdapter
from pydantic_settings import BaseSettings, SettingsConfigDict

from app.platforms import Platform, PlatformError, call
from app.platforms.signin import Profile, parse

PLATFORM = Platform(
    name="GitHub",
    kind="backend",
    docs="https://docs.github.com/en/apps/oauth-apps/building-oauth-apps/authorizing-oauth-apps",
    tested="fake",
)
AUTHORIZE_URL = "https://github.com/login/oauth/authorize"
TOKEN_URL = "https://github.com/login/oauth/access_token"
API = "https://api.github.com"
API_VERSION = "2026-03-10"


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="GITHUB_", env_file=".env", extra="ignore")

    client_id: str | None = None
    client_secret: str | None = None


class GithubTokens(BaseModel):
    # A refused exchange comes back as status 200 without access_token; its error text is not kept.
    access_token: str | None = None


class GithubUser(BaseModel):
    id: int


class GithubEmail(BaseModel):
    email: str
    primary: bool
    verified: bool


TOKENS: TypeAdapter[GithubTokens] = TypeAdapter(GithubTokens)
USER: TypeAdapter[GithubUser] = TypeAdapter(GithubUser)
EMAILS: TypeAdapter[list[GithubEmail]] = TypeAdapter(list[GithubEmail])


class Github:
    PLATFORM = PLATFORM

    def __init__(self, id: str, client_id: str, client_secret: str) -> None:
        self.id = id
        self.client_id = client_id
        self.client_secret = client_secret

    def authorize_url(self, state: str, challenge: str, redirect_uri: str) -> str:
        query = urlencode(
            {
                "client_id": self.client_id,
                "redirect_uri": redirect_uri,
                "scope": "user:email",
                "state": state,
                "code_challenge": challenge,
                "code_challenge_method": "S256",
            }
        )
        return f"{AUTHORIZE_URL}?{query}"

    async def profile(
        self, http: httpx.AsyncClient, code: str, verifier: str, redirect_uri: str
    ) -> Profile:
        form: dict[str, Any] = {
            "client_id": self.client_id,
            "client_secret": self.client_secret,
            "code": code,
            "redirect_uri": redirect_uri,
            "code_verifier": verifier,
        }
        token_request = http.build_request(
            "POST", TOKEN_URL, data=form, headers={"Accept": "application/json"}
        )
        tokens = parse(self.id, TOKENS, await call(self.id, http, token_request))
        if tokens.access_token is None:
            raise PlatformError(self.id, None, "no_token")
        headers = {
            "Authorization": f"Bearer {tokens.access_token}",
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": API_VERSION,
        }
        user = parse(
            self.id,
            USER,
            await call(self.id, http, http.build_request("GET", f"{API}/user", headers=headers)),
        )
        emails = parse(
            self.id,
            EMAILS,
            await call(
                self.id, http, http.build_request("GET", f"{API}/user/emails", headers=headers)
            ),
        )
        primary = next((item for item in emails if item.primary and item.verified), None)
        if primary is None:
            return Profile(subject=str(user.id), email="", email_verified=False)
        return Profile(subject=str(user.id), email=primary.email.lower(), email_verified=True)


def connect(id: str) -> Github | None:
    settings = Settings()
    if settings.client_id and settings.client_secret:
        return Github(id, settings.client_id, settings.client_secret)
    return None
