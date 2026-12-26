"""Okta sign-in with the authorization code flow and PKCE, over OpenID Connect.

Sources: https://developer.okta.com/docs/guides/implement-grant-type/authcode/main/ (the
authorize, token and Basic login), https://developer.okta.com/docs/guides/implement-grant-type/authcodepkce/main/
(code_verifier), https://developer.okta.com/docs/reference/api/oidc/ (the userinfo address and
email_verified: "True if the user's email address (Okta primary email) has been verified").
"""

from pydantic import field_validator

from app.platforms import Platform, PlatformSettings, secure_address
from app.platforms.oidc import Oidc, Service

PLATFORM = Platform(
    name="Okta",
    kind="backend",
    docs="https://developer.okta.com/docs/reference/api/oidc/",
    tested="fake",
)


class Settings(PlatformSettings):
    okta_url: str | None = None
    okta_client_id: str | None = None
    okta_client_secret: str | None = None

    @field_validator("okta_url")
    @classmethod
    def secure(cls, value: str | None) -> str | None:
        return None if value is None else secure_address(value)


def connect(id: str) -> Oidc | None:
    settings = Settings.read()
    if settings.okta_url and settings.okta_client_id and settings.okta_client_secret:
        base = settings.okta_url
        service = Service(
            platform=PLATFORM,
            authorize_url=f"{base}/oauth2/v1/authorize",
            token_url=f"{base}/oauth2/v1/token",
            userinfo_url=f"{base}/oauth2/v1/userinfo",
            scope="openid email",
            basic_login=True,
        )
        return Oidc(service, id, settings.okta_client_id, settings.okta_client_secret)
    return None
