"""Sign In with LinkedIn using OpenID Connect.

Sources: https://learn.microsoft.com/en-us/linkedin/consumer/integrations/self-serve/sign-in-with-linkedin-v2
(addresses, scopes, userinfo, email_verified: "Indicator that Member's primary email has been
verified.") and https://learn.microsoft.com/en-us/linkedin/shared/authentication/authorization-code-flow.
"""

from app.platforms import Platform, PlatformSettings
from app.platforms.oidc import Oidc, Service

PLATFORM = Platform(
    name="LinkedIn",
    kind="backend",
    docs="https://learn.microsoft.com/en-us/linkedin/consumer/integrations/self-serve/sign-in-with-linkedin-v2",
    tested="fake",
)


class Settings(PlatformSettings):
    linkedin_client_id: str | None = None
    linkedin_client_secret: str | None = None


def connect(id: str) -> Oidc | None:
    settings = Settings.read()
    if settings.linkedin_client_id and settings.linkedin_client_secret:
        service = Service(
            platform=PLATFORM,
            authorize_url="https://www.linkedin.com/oauth/v2/authorization",
            token_url="https://www.linkedin.com/oauth/v2/accessToken",
            userinfo_url="https://api.linkedin.com/v2/userinfo",
            scope="openid profile email",
            basic_login=False,
            pkce=False,
        )
        return Oidc(service, id, settings.linkedin_client_id, settings.linkedin_client_secret)
    return None
