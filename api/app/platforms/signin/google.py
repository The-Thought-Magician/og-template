"""Google sign-in with OpenID Connect and the authorization code flow with PKCE.

Sources: https://developers.google.com/identity/openid-connect/openid-connect (endpoints,
scope, userinfo), https://developers.google.com/identity/protocols/oauth2/native-app (PKCE
parameters, S256), https://developers.google.com/identity/protocols/oauth2/web-server (token
request).
"""

from typing import Any
from urllib.parse import urlencode

import httpx
from pydantic import BaseModel, TypeAdapter
from pydantic_settings import BaseSettings, SettingsConfigDict

from app.platforms import Platform, call
from app.platforms.signin import Profile, parse

PLATFORM = Platform(
    name="Google",
    kind="backend",
    docs="https://developers.google.com/identity/openid-connect/openid-connect",
    tested="fake",
)
AUTHORIZE_URL = "https://accounts.google.com/o/oauth2/v2/auth"
TOKEN_URL = "https://oauth2.googleapis.com/token"
USERINFO_URL = "https://openidconnect.googleapis.com/v1/userinfo"


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="GOOGLE_", env_file=".env", extra="ignore")

    client_id: str | None = None
    client_secret: str | None = None


class Tokens(BaseModel):
    access_token: str


class Claims(BaseModel):
    sub: str
    email: str
    # The sample on the page is the text "true"; pydantic reads it as a bool.
    email_verified: bool


TOKENS: TypeAdapter[Tokens] = TypeAdapter(Tokens)
CLAIMS: TypeAdapter[Claims] = TypeAdapter(Claims)


class Google:
    PLATFORM = PLATFORM

    def __init__(self, id: str, client_id: str, client_secret: str) -> None:
        self.id = id
        self.client_id = client_id
        self.client_secret = client_secret

    def authorize_url(self, state: str, challenge: str, redirect_uri: str) -> str:
        query = urlencode(
            {
                "response_type": "code",
                "client_id": self.client_id,
                "redirect_uri": redirect_uri,
                "scope": "openid email",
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
            "code": code,
            "client_id": self.client_id,
            "client_secret": self.client_secret,
            "redirect_uri": redirect_uri,
            "grant_type": "authorization_code",
            "code_verifier": verifier,
        }
        tokens_response = await call(
            self.id, http, http.build_request("POST", TOKEN_URL, data=form)
        )
        tokens = parse(self.id, TOKENS, tokens_response)
        claims_response = await call(
            self.id,
            http,
            http.build_request(
                "GET", USERINFO_URL, headers={"Authorization": f"Bearer {tokens.access_token}"}
            ),
        )
        claims = parse(self.id, CLAIMS, claims_response)
        return Profile(
            subject=claims.sub, email=claims.email.lower(), email_verified=claims.email_verified
        )


def connect(id: str) -> Google | None:
    settings = Settings()
    if settings.client_id and settings.client_secret:
        return Google(id, settings.client_id, settings.client_secret)
    return None
