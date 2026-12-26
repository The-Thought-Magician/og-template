"""Discord sign-in with OAuth 2 and the current user.

Sources: https://docs.discord.com/developers/topics/oauth2 (addresses, Basic login, PKCE),
https://docs.discord.com/developers/reference (the API base) and
https://docs.discord.com/developers/resources/user (verified: "whether the email on this account
has been verified").
"""

from app.platforms import Platform, PlatformSettings
from app.platforms.oidc import Oidc, Service

PLATFORM = Platform(
    name="Discord",
    kind="backend",
    docs="https://docs.discord.com/developers/resources/user",
    tested="fake",
)


class Settings(PlatformSettings):
    discord_client_id: str | None = None
    discord_client_secret: str | None = None


def connect(id: str) -> Oidc | None:
    settings = Settings.read()
    if settings.discord_client_id and settings.discord_client_secret:
        service = Service(
            platform=PLATFORM,
            authorize_url="https://discord.com/oauth2/authorize",
            token_url="https://discord.com/api/oauth2/token",
            userinfo_url="https://discord.com/api/users/@me",
            scope="identify email",
            basic_login=True,
            subject="id",
            verified="verified",
        )
        return Oidc(service, id, settings.discord_client_id, settings.discord_client_secret)
    return None
