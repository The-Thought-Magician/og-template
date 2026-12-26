"""Rocket.Chat incoming integrations."""

import httpx
from pydantic import SecretStr

from app.platforms import Platform, PlatformSettings
from app.platforms.alerts import Alerter
from app.platforms.alerts.webhook import Webhook, text

PLATFORM = Platform(
    name="Rocket.Chat",
    kind="devops",
    docs="https://docs.rocket.chat/docs/integrations",
    tested="fake",
)


class Settings(PlatformSettings):
    rocketchat_webhook_url: SecretStr


def connect(http: httpx.AsyncClient) -> Alerter:
    url = Settings.read().rocketchat_webhook_url.get_secret_value()
    return Webhook(PLATFORM.name, http, url, text)
