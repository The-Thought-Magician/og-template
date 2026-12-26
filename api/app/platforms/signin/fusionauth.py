"""FusionAuth sign-in with OpenID Connect and PKCE.

Sources, under https://fusionauth.io/docs/apis/oauth/: authorize, token and userinfo
(email_verified: "This value is true when the email is verified.").
"""

from pydantic import field_validator

from app.platforms import Platform, PlatformSettings, secure_address
from app.platforms.oidc import Oidc, Service

PLATFORM = Platform(
    name="FusionAuth",
    kind="backend",
    docs="https://fusionauth.io/docs/apis/oauth/userinfo",
    tested="fake",
)


class Settings(PlatformSettings):
    fusionauth_url: str | None = None
    fusionauth_client_id: str | None = None
    fusionauth_client_secret: str | None = None

    @field_validator("fusionauth_url")
    @classmethod
    def secure(cls, value: str | None) -> str | None:
        return None if value is None else secure_address(value)


def connect(id: str) -> Oidc | None:
    settings = Settings.read()
    if (
        settings.fusionauth_url
        and settings.fusionauth_client_id
        and settings.fusionauth_client_secret
    ):
        base = settings.fusionauth_url
        service = Service(
            platform=PLATFORM,
            authorize_url=f"{base}/oauth2/authorize",
            token_url=f"{base}/oauth2/token",
            userinfo_url=f"{base}/oauth2/userinfo",
            scope="openid email",
            basic_login=True,
        )
        return Oidc(service, id, settings.fusionauth_client_id, settings.fusionauth_client_secret)
    return None
