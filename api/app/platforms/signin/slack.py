"""Slack sign-in with OpenID Connect ("Sign in with Slack"). The email must be asked for by scope.

Source: https://docs.slack.dev/authentication/sign-in-with-slack (the authorize address with
scope "openid profile email", the token method openid.connect.token, the userInfo method, and
the answer with sub, email and email_verified). Slack documents no PKCE, so PKCE is off.
"""

from app.platforms import Platform, PlatformSettings
from app.platforms.oidc import Oidc, Service

PLATFORM = Platform(
    name="Slack",
    kind="backend",
    docs="https://docs.slack.dev/authentication/sign-in-with-slack",
    tested="fake",
)


class Settings(PlatformSettings):
    slack_client_id: str | None = None
    slack_client_secret: str | None = None


def connect(id: str) -> Oidc | None:
    settings = Settings.read()
    if settings.slack_client_id and settings.slack_client_secret:
        service = Service(
            platform=PLATFORM,
            authorize_url="https://slack.com/openid/connect/authorize",
            token_url="https://slack.com/api/openid.connect.token",
            userinfo_url="https://slack.com/api/openid.connect.userInfo",
            scope="openid profile email",
            basic_login=False,
            pkce=False,
        )
        return Oidc(service, id, settings.slack_client_id, settings.slack_client_secret)
    return None
