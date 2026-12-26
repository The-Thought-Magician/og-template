"""Sign-in over OpenID Connect: the code exchange with PKCE, then the userinfo claims.

Platform files in app/platforms/signin/ give their addresses and login style. The file is
outside that folder so the sign-in loader never takes it for a provider.
"""

from dataclasses import dataclass
from urllib.parse import urlencode, urlsplit

import httpx
from pydantic import BaseModel, StrictBool, TypeAdapter

from app.platforms import Platform, basic, call
from app.platforms.signin import Profile, parse


@dataclass(frozen=True)
class Service:
    platform: Platform
    authorize_url: str
    token_url: str
    userinfo_url: str
    scope: str
    # Some servers take the client login as HTTP Basic, others as fields of the form.
    basic_login: bool


class Tokens(BaseModel):
    access_token: str


class Claims(BaseModel):
    sub: str
    email: str | None = None
    # Only a real true counts. A missing claim is not a verified email.
    email_verified: StrictBool | None = None


TOKENS: TypeAdapter[Tokens] = TypeAdapter(Tokens)
CLAIMS: TypeAdapter[Claims] = TypeAdapter(Claims)


def https_base(value: str) -> str:
    """A server address that is https, or http on localhost only. The value is never echoed."""
    url = urlsplit(value)
    if url.hostname and (
        url.scheme == "https" or (url.scheme, url.hostname) == ("http", "localhost")
    ):
        return value.rstrip("/")
    raise ValueError("The sign-in server address must use https, except localhost.")


class Oidc:
    def __init__(self, service: Service, id: str, client_id: str, client_secret: str) -> None:
        self.PLATFORM = service.platform
        self.service = service
        self.id = id
        self.client_id = client_id
        self.client_secret = client_secret

    def authorize_url(self, state: str, challenge: str, redirect_uri: str) -> str:
        query = urlencode(
            {
                "response_type": "code",
                "client_id": self.client_id,
                "redirect_uri": redirect_uri,
                "scope": self.service.scope,
                "state": state,
                "code_challenge": challenge,
                "code_challenge_method": "S256",
            }
        )
        return f"{self.service.authorize_url}?{query}"

    async def profile(
        self, http: httpx.AsyncClient, code: str, verifier: str, redirect_uri: str
    ) -> Profile:
        form = {"grant_type": "authorization_code", "code": code, "redirect_uri": redirect_uri}
        form["code_verifier"] = verifier
        headers = {"Accept": "application/json"}
        if self.service.basic_login:
            headers["Authorization"] = basic(self.client_id, self.client_secret)
        else:
            form |= {"client_id": self.client_id, "client_secret": self.client_secret}
        tokens_request = http.build_request(
            "POST", self.service.token_url, data=form, headers=headers
        )
        tokens = parse(self.id, TOKENS, await call(self.id, http, tokens_request))
        userinfo_request = http.build_request(
            "GET",
            self.service.userinfo_url,
            headers={"Authorization": f"Bearer {tokens.access_token}"},
        )
        claims = parse(self.id, CLAIMS, await call(self.id, http, userinfo_request))
        verified = claims.email_verified is True
        email = claims.email.lower() if verified and claims.email else ""
        return Profile(subject=claims.sub, email=email, email_verified=verified)
