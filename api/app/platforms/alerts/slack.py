"""Slack incoming webhooks."""

import httpx
from pydantic import SecretStr

from app.platforms import Platform, PlatformSettings
from app.platforms.alerts import Alerter
from app.platforms.alerts.webhook import Webhook, text

PLATFORM = Platform(
    name="Slack",
    kind="devops",
    docs="https://docs.slack.dev/messaging/sending-messages-using-incoming-webhooks",
    tested="fake",
)


class Settings(PlatformSettings):
    slack_webhook_url: SecretStr


def connect(http: httpx.AsyncClient) -> Alerter:
    url = Settings.read().slack_webhook_url.get_secret_value()
    return Webhook(PLATFORM.name, http, url, text)
