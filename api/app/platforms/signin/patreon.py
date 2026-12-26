"""Patreon sign-in with OAuth 2 and the v2 identity.

Source: https://docs.patreon.com/ (authorize, token, GET /api/oauth2/v2/identity and
is_email_verified: "true if the user has confirmed their email.").
"""

from app.platforms import Platform, PlatformSettings
from app.platforms.oidc import Oidc, Service

PLATFORM = Platform(
    name="Patreon",
    kind="backend",
    docs="https://docs.patreon.com/",
    tested="fake",
)


class Settings(PlatformSettings):
    patreon_client_id: str | None = None
    patreon_client_secret: str | None = None


def connect(id: str) -> Oidc | None:
    settings = Settings.read()
    if settings.patreon_client_id and settings.patreon_client_secret:
        service = Service(
            platform=PLATFORM,
            authorize_url="https://www.patreon.com/oauth2/authorize",
            token_url="https://www.patreon.com/api/oauth2/token",
            userinfo_url="https://www.patreon.com/api/oauth2/v2/identity?fields%5Buser%5D=email%2Cis_email_verified",
            scope="identity identity[email]",
            basic_login=False,
            pkce=False,
            subject="data.id",
            email="data.attributes.email",
            verified="data.attributes.is_email_verified",
        )
        return Oidc(service, id, settings.patreon_client_id, settings.patreon_client_secret)
    return None
