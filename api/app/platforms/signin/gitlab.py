"""GitLab sign-in with OpenID Connect and PKCE. The server is GitLab.com unless set.

Sources: https://docs.gitlab.com/api/oauth2/ (authorize, token and the code_verifier parameter),
https://docs.gitlab.com/integration/openid_connect_provider/ (the userinfo address /oauth/userinfo,
and email_verified: "Whether the user's email address is verified"). A self-hosted server must
be https, except localhost.
"""

from pydantic import field_validator

from app.platforms import Platform, PlatformSettings, secure_address
from app.platforms.oidc import Oidc, Service

PLATFORM = Platform(
    name="GitLab",
    kind="backend",
    docs="https://docs.gitlab.com/integration/openid_connect_provider/",
    tested="fake",
)


class Settings(PlatformSettings):
    gitlab_url: str = "https://gitlab.com"
    gitlab_client_id: str | None = None
    gitlab_client_secret: str | None = None

    @field_validator("gitlab_url")
    @classmethod
    def secure(cls, value: str) -> str:
        return secure_address(value)


def connect(id: str) -> Oidc | None:
    settings = Settings.read()
    if settings.gitlab_client_id and settings.gitlab_client_secret:
        base = settings.gitlab_url
        service = Service(
            platform=PLATFORM,
            authorize_url=f"{base}/oauth/authorize",
            token_url=f"{base}/oauth/token",
            userinfo_url=f"{base}/oauth/userinfo",
            scope="openid email",
            basic_login=False,
        )
        return Oidc(service, id, settings.gitlab_client_id, settings.gitlab_client_secret)
    return None
