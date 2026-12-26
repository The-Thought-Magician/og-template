"""Auth0 sign-in for a regular web application, which authenticates with its client secret.

Sources, under https://auth0.com/docs/api/authentication/:
authorization-code-flow/authorize-application.md, authorization-code-flow/get-token.md and
user-profile/get-user-info.md (email_verified: "Whether the user's email address has been
verified."). PKCE is documented as a flow without the secret, so it is not sent.
"""

from pydantic import field_validator

from app.platforms import Platform, PlatformSettings, secure_address
from app.platforms.oidc import Oidc, Service

PLATFORM = Platform(
    name="Auth0",
    kind="backend",
    docs="https://auth0.com/docs/api/authentication/user-profile/get-user-info.md",
    tested="fake",
)


class Settings(PlatformSettings):
    auth0_url: str | None = None
    auth0_client_id: str | None = None
    auth0_client_secret: str | None = None

    @field_validator("auth0_url")
    @classmethod
    def secure(cls, value: str | None) -> str | None:
        return None if value is None else secure_address(value)


def connect(id: str) -> Oidc | None:
    settings = Settings.read()
    if settings.auth0_url and settings.auth0_client_id and settings.auth0_client_secret:
        base = settings.auth0_url
        service = Service(
            platform=PLATFORM,
            authorize_url=f"{base}/authorize",
            token_url=f"{base}/oauth/token",
            userinfo_url=f"{base}/userinfo",
            scope="openid email",
            basic_login=False,
            pkce=False,
        )
        return Oidc(service, id, settings.auth0_client_id, settings.auth0_client_secret)
    return None
