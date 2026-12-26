"""Kakao Login. The address counts only when Kakao says it is both valid and verified.

Source: https://developers.kakao.com/docs/en/kakaologin/rest-api (is_email_verified: "Whether email
address is verified."). The app must have the account_email consent item.
"""

from app.platforms import Platform, PlatformSettings
from app.platforms.oidc import Oidc, Service

PLATFORM = Platform(
    name="Kakao",
    kind="backend",
    docs="https://developers.kakao.com/docs/en/kakaologin/rest-api",
    tested="fake",
)


class Settings(PlatformSettings):
    kakao_client_id: str | None = None
    kakao_client_secret: str | None = None


def connect(id: str) -> Oidc | None:
    settings = Settings.read()
    if settings.kakao_client_id and settings.kakao_client_secret:
        service = Service(
            platform=PLATFORM,
            authorize_url="https://kauth.kakao.com/oauth/authorize",
            token_url="https://kauth.kakao.com/oauth/token",
            userinfo_url="https://kapi.kakao.com/v2/user/me",
            scope="account_email",
            basic_login=False,
            pkce=False,
            subject="id",
            email="kakao_account.email",
            verified="kakao_account.is_email_verified",
            valid="kakao_account.is_email_valid",
        )
        return Oidc(service, id, settings.kakao_client_id, settings.kakao_client_secret)
    return None
