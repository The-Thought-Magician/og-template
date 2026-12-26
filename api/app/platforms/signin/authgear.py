"""Authgear sign-in with OpenID Connect.

Sources: https://docs.authgear.com/get-started/regular-web-app/express (authorize and token, with
the secret in the form) and https://docs.authgear.com/reference/apis/oauth-2.0-and-openid-connect-oidc/userinfo
(email_verified: "contains a boolean value that represents the current status of the user's email
verification.").
"""

from pydantic import field_validator

from app.platforms import Platform, PlatformSettings, secure_address
from app.platforms.oidc import Oidc, Service

PLATFORM = Platform(
    name="Authgear",
    kind="backend",
    docs="https://docs.authgear.com/reference/apis/oauth-2.0-and-openid-connect-oidc/userinfo",
    tested="fake",
)


class Settings(PlatformSettings):
    authgear_url: str | None = None
    authgear_client_id: str | None = None
    authgear_client_secret: str | None = None

    @field_validator("authgear_url")
    @classmethod
    def secure(cls, value: str | None) -> str | None:
        return None if value is None else secure_address(value)


def connect(id: str) -> Oidc | None:
    settings = Settings.read()
    if settings.authgear_url and settings.authgear_client_id and settings.authgear_client_secret:
        base = settings.authgear_url
        service = Service(
            platform=PLATFORM,
            authorize_url=f"{base}/oauth2/authorize",
            token_url=f"{base}/oauth2/token",
            userinfo_url=f"{base}/oauth2/userinfo",
            scope="openid email",
            basic_login=False,
            pkce=False,
        )
        return Oidc(service, id, settings.authgear_client_id, settings.authgear_client_secret)
    return None
