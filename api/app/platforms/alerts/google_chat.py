"""Google Chat incoming webhooks."""

import httpx
from pydantic import SecretStr

from app.platforms import Platform, PlatformSettings
from app.platforms.alerts import Alerter
from app.platforms.alerts.webhook import Webhook, text

PLATFORM = Platform(
    name="Google Chat",
    kind="devops",
    docs="https://developers.google.com/workspace/chat/quickstart/webhooks",
    tested="fake",
)


class Settings(PlatformSettings):
    google_chat_webhook_url: SecretStr


def connect(http: httpx.AsyncClient) -> Alerter:
    url = Settings.read().google_chat_webhook_url.get_secret_value()
    return Webhook(PLATFORM.name, http, url, text)
