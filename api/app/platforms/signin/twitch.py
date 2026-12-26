"""Twitch sign-in with OpenID Connect. The email claims must be asked for by name.

Source: https://dev.twitch.tv/docs/authentication/getting-tokens-oidc/ (email_verified: "A Boolean
value that indicates whether Twitch has verified the user's email address.").
"""

from app.platforms import Platform, PlatformSettings
from app.platforms.oidc import Oidc, Service

PLATFORM = Platform(
    name="Twitch",
    kind="backend",
    docs="https://dev.twitch.tv/docs/authentication/getting-tokens-oidc/",
    tested="fake",
)


class Settings(PlatformSettings):
    twitch_client_id: str | None = None
    twitch_client_secret: str | None = None


def connect(id: str) -> Oidc | None:
    settings = Settings.read()
    if settings.twitch_client_id and settings.twitch_client_secret:
        service = Service(
            platform=PLATFORM,
            authorize_url="https://id.twitch.tv/oauth2/authorize",
            token_url="https://id.twitch.tv/oauth2/token",
            userinfo_url="https://id.twitch.tv/oauth2/userinfo",
            scope="openid user:read:email",
            basic_login=False,
            pkce=False,
            extra={"claims": '{"userinfo":{"email":null,"email_verified":null}}'},
        )
        return Oidc(service, id, settings.twitch_client_id, settings.twitch_client_secret)
    return None
