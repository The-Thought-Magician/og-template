"""ZITADEL sign-in with OpenID Connect and PKCE.

Sources: https://zitadel.com/docs/apis/openidoauth/endpoints and
https://zitadel.com/docs/apis/openidoauth/claims (email_verified: "Boolean if the email was
verified by ZITADEL").
"""

from pydantic import field_validator

from app.platforms import Platform, PlatformSettings, secure_address
from app.platforms.oidc import Oidc, Service

PLATFORM = Platform(
    name="ZITADEL",
    kind="backend",
    docs="https://zitadel.com/docs/apis/openidoauth/claims",
    tested="fake",
)


class Settings(PlatformSettings):
    zitadel_url: str | None = None
    zitadel_client_id: str | None = None
    zitadel_client_secret: str | None = None

    @field_validator("zitadel_url")
    @classmethod
    def secure(cls, value: str | None) -> str | None:
        return None if value is None else secure_address(value)


def connect(id: str) -> Oidc | None:
    settings = Settings.read()
    if settings.zitadel_url and settings.zitadel_client_id and settings.zitadel_client_secret:
        base = settings.zitadel_url
        service = Service(
            platform=PLATFORM,
            authorize_url=f"{base}/oauth/v2/authorize",
            token_url=f"{base}/oauth/v2/token",
            userinfo_url=f"{base}/oidc/v1/userinfo",
            scope="openid email",
            basic_login=True,
        )
        return Oidc(service, id, settings.zitadel_client_id, settings.zitadel_client_secret)
    return None
