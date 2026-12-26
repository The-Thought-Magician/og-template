"""Sign In With Yahoo, with PKCE and the nonce its page requires.

Sources: https://developer.yahoo.com/sign-in-with-yahoo/ (email_verified: "the Boolean flag letting
Clients know if the given email address has been verified by Yahoo.") and
https://api.login.yahoo.com/.well-known/openid-configuration.
"""

from app.platforms import Platform, PlatformSettings
from app.platforms.oidc import Oidc, Service

PLATFORM = Platform(
    name="Yahoo",
    kind="backend",
    docs="https://developer.yahoo.com/sign-in-with-yahoo/",
    tested="fake",
)


class Settings(PlatformSettings):
    yahoo_client_id: str | None = None
    yahoo_client_secret: str | None = None


def connect(id: str) -> Oidc | None:
    settings = Settings.read()
    if settings.yahoo_client_id and settings.yahoo_client_secret:
        service = Service(
            platform=PLATFORM,
            authorize_url="https://api.login.yahoo.com/oauth2/request_auth",
            token_url="https://api.login.yahoo.com/oauth2/get_token",
            userinfo_url="https://api.login.yahoo.com/openid/v1/userinfo",
            scope="openid email",
            basic_login=True,
            nonce=True,
        )
        return Oidc(service, id, settings.yahoo_client_id, settings.yahoo_client_secret)
    return None
