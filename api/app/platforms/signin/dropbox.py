"""Dropbox sign-in with OAuth 2, PKCE and the current account.

Sources: https://docs.dropboxapi.com/dropbox-api/docs/oauth,
https://www.dropbox.com/.well-known/openid-configuration (the token address) and
https://github.com/dropbox/dropbox-api-spec/blob/main/users.stone (get_current_account,
email_verified: "Whether the user has verified their email address.").
"""

from app.platforms import Platform, PlatformSettings
from app.platforms.oidc import Oidc, Service

PLATFORM = Platform(
    name="Dropbox",
    kind="backend",
    docs="https://docs.dropboxapi.com/dropbox-api/docs/oauth",
    tested="fake",
)


class Settings(PlatformSettings):
    dropbox_client_id: str | None = None
    dropbox_client_secret: str | None = None


def connect(id: str) -> Oidc | None:
    settings = Settings.read()
    if settings.dropbox_client_id and settings.dropbox_client_secret:
        service = Service(
            platform=PLATFORM,
            authorize_url="https://www.dropbox.com/oauth2/authorize",
            token_url="https://api.dropboxapi.com/oauth2/token",
            userinfo_url="https://api.dropboxapi.com/2/users/get_current_account",
            scope="account_info.read",
            basic_login=True,
            userinfo_method="POST",
            subject="account_id",
        )
        return Oidc(service, id, settings.dropbox_client_id, settings.dropbox_client_secret)
    return None
