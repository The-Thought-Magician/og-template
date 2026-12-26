"""Sign in using Zoho. The data center is Zoho.com unless ZOHO_URL names another, such as
https://accounts.zoho.eu.

Sources: https://www.zoho.com/accounts/protocol/oauth/sign-in-using-zoho.html (email_verified:
"Indicates whether the email address of the user is verified or not.") and
https://accounts.zoho.com/.well-known/openid-configuration (the userinfo address).
"""

from pydantic import field_validator

from app.platforms import Platform, PlatformSettings, secure_address
from app.platforms.oidc import Oidc, Service

PLATFORM = Platform(
    name="Zoho",
    kind="backend",
    docs="https://www.zoho.com/accounts/protocol/oauth/sign-in-using-zoho.html",
    tested="fake",
)


class Settings(PlatformSettings):
    zoho_url: str = "https://accounts.zoho.com"
    zoho_client_id: str | None = None
    zoho_client_secret: str | None = None

    @field_validator("zoho_url")
    @classmethod
    def secure(cls, value: str) -> str:
        return secure_address(value)


def connect(id: str) -> Oidc | None:
    settings = Settings.read()
    if settings.zoho_client_id and settings.zoho_client_secret:
        base = settings.zoho_url
        service = Service(
            platform=PLATFORM,
            authorize_url=f"{base}/oauth/v2/auth",
            token_url=f"{base}/oauth/v2/token",
            userinfo_url=f"{base}/oauth/v2/userinfo",
            scope="openid email",
            basic_login=False,
            pkce=False,
        )
        return Oidc(service, id, settings.zoho_client_id, settings.zoho_client_secret)
    return None
