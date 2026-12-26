"""Sign-in with OAuth 2 and a userinfo answer, as in OpenID Connect: the code exchange, then claims.

Platform files in app/platforms/signin/ give their addresses and login style. The file is
outside that folder so the sign-in loader never takes it for a provider.
"""

from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import urlencode

import httpx
from pydantic import BaseModel, StrictBool, StrictInt, StrictStr, TypeAdapter, ValidationError

from app.platforms import Platform, PlatformError, basic, call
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
    # Only where the provider documents it. The state in our cookie protects the callback anyway.
    pkce: bool = True
    # Other parameters the provider wants on the authorize address.
    extra: Mapping[str, str] = field(default_factory=dict[str, str])
    # For a provider that requires a nonce. Its ID token is not read, so the state serves.
    nonce: bool = False
    userinfo_method: str = "GET"
    # Where the claims are in the userinfo answer, as keys separated by dots.
    subject: str = "sub"
    email: str = "email"
    verified: str = "email_verified"
    # A second field that must also be true, for a provider that can withdraw an address.
    valid: str | None = None


class Tokens(BaseModel):
    access_token: str


class Claims(BaseModel):
    sub: StrictStr | StrictInt
    email: str | None = None
    # Only a real true counts. A missing claim is not a verified email.
    email_verified: StrictBool | None = None
    valid: StrictBool | None = None


TOKENS: TypeAdapter[Tokens] = TypeAdapter(Tokens)
ANSWER: TypeAdapter[dict[str, Any]] = TypeAdapter(dict[str, Any])


class Oidc:
    def __init__(self, service: Service, id: str, client_id: str, client_secret: str) -> None:
        self.PLATFORM = service.platform
        self.service = service
        self.id = id
        self.client_id = client_id
        self.client_secret = client_secret

    def authorize_url(self, state: str, challenge: str, redirect_uri: str) -> str:
        query = {
            "response_type": "code",
            "client_id": self.client_id,
            "redirect_uri": redirect_uri,
            "scope": self.service.scope,
            "state": state,
            **self.service.extra,
        }
        if self.service.nonce:
            query["nonce"] = state
        if self.service.pkce:
            query |= {"code_challenge": challenge, "code_challenge_method": "S256"}
        return f"{self.service.authorize_url}?{urlencode(query)}"

    async def profile(
        self, http: httpx.AsyncClient, code: str, verifier: str, redirect_uri: str
    ) -> Profile:
        form = {"grant_type": "authorization_code", "code": code, "redirect_uri": redirect_uri}
        if self.service.pkce:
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
            self.service.userinfo_method,
            self.service.userinfo_url,
            headers={"Authorization": f"Bearer {tokens.access_token}"},
        )
        answer = parse(self.id, ANSWER, await call(self.id, http, userinfo_request))
        claims = self._claims(answer)
        verified = claims.email_verified is True
        if self.service.valid is not None:
            verified = verified and claims.valid is True
        email = claims.email.lower() if verified and claims.email else ""
        return Profile(subject=str(claims.sub), email=email, email_verified=verified)

    def _claims(self, answer: dict[str, Any]) -> Claims:
        paths = {
            "sub": self.service.subject,
            "email": self.service.email,
            "email_verified": self.service.verified,
        }
        if self.service.valid is not None:
            paths["valid"] = self.service.valid
        try:
            return Claims.model_validate({name: _at(answer, path) for name, path in paths.items()})
        except (ValidationError, TypeError, AttributeError):
            # The answer is left out of the error on purpose: it holds personal data.
            raise PlatformError(self.id, None, "unexpected_answer") from None


def _at(answer: dict[str, Any], path: str) -> object:
    value: Any = answer
    for key in path.split("."):
        value = value.get(key)
        if value is None:
            break
    return value
