"""Mattermost incoming webhooks."""

import httpx
from pydantic import SecretStr

from app.platforms import Platform, PlatformSettings
from app.platforms.alerts import Alerter
from app.platforms.alerts.webhook import Webhook, text

PLATFORM = Platform(
    name="Mattermost",
    kind="devops",
    docs="https://developers.mattermost.com/integrate/webhooks/incoming/",
    tested="fake",
)


class Settings(PlatformSettings):
    mattermost_webhook_url: SecretStr


def connect(http: httpx.AsyncClient) -> Alerter:
    url = Settings.read().mattermost_webhook_url.get_secret_value()
    return Webhook(PLATFORM.name, http, url, text)
