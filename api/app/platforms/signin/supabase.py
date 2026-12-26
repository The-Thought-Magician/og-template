"""Sign-in with a Supabase project as the OAuth 2.1 server. PKCE is required there.

Source: https://supabase.com/docs/guides/auth/oauth-server/oauth-flows (addresses, Basic login,
email_verified: "Whether the email is verified").
"""

from pydantic import field_validator

from app.platforms import Platform, PlatformSettings, secure_address
from app.platforms.oidc import Oidc, Service

PLATFORM = Platform(
    name="Supabase Auth",
    kind="backend",
    docs="https://supabase.com/docs/guides/auth/oauth-server/oauth-flows",
    tested="fake",
)


class Settings(PlatformSettings):
    supabase_oauth_url: str | None = None
    supabase_oauth_client_id: str | None = None
    supabase_oauth_client_secret: str | None = None

    @field_validator("supabase_oauth_url")
    @classmethod
    def secure(cls, value: str | None) -> str | None:
        return None if value is None else secure_address(value)


def connect(id: str) -> Oidc | None:
    settings = Settings.read()
    if (
        settings.supabase_oauth_url
        and settings.supabase_oauth_client_id
        and settings.supabase_oauth_client_secret
    ):
        base = settings.supabase_oauth_url
        service = Service(
            platform=PLATFORM,
            authorize_url=f"{base}/auth/v1/oauth/authorize",
            token_url=f"{base}/auth/v1/oauth/token",
            userinfo_url=f"{base}/auth/v1/oauth/userinfo",
            scope="openid email",
            basic_login=True,
        )
        return Oidc(
            service, id, settings.supabase_oauth_client_id, settings.supabase_oauth_client_secret
        )
    return None
