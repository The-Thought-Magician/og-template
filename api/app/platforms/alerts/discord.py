"""Discord webhooks."""

import httpx
from pydantic import SecretStr

from app.platforms import Platform, PlatformSettings
from app.platforms.alerts import Alert, Alerter
from app.platforms.alerts.webhook import Webhook

PLATFORM = Platform(
    name="Discord",
    kind="devops",
    docs="https://discord.com/developers/docs/resources/webhook",
    tested="fake",
)


class Settings(PlatformSettings):
    discord_webhook_url: SecretStr


def _message(alert: Alert) -> object:
    # No mention in the text may ping anyone. 2000 characters is Discord's limit.
    return {"content": alert.line[:2000], "allowed_mentions": {"parse": []}}


def connect(http: httpx.AsyncClient) -> Alerter:
    url = Settings.read().discord_webhook_url.get_secret_value()
    return Webhook(PLATFORM.name, http, url, _message)
