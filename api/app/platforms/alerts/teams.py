"""Microsoft Teams, through a webhook made with the Workflows app."""

import httpx
from pydantic import SecretStr

from app.platforms import Platform, PlatformSettings
from app.platforms.alerts import Alerter
from app.platforms.alerts.webhook import Webhook, text

PLATFORM = Platform(
    name="Microsoft Teams",
    kind="devops",
    docs="https://learn.microsoft.com/en-us/microsoftteams/platform/webhooks-and-connectors/how-to/connectors-using",
    tested="fake",
)


class Settings(PlatformSettings):
    teams_webhook_url: SecretStr


def connect(http: httpx.AsyncClient) -> Alerter:
    url = Settings.read().teams_webhook_url.get_secret_value()
    return Webhook(PLATFORM.name, http, url, text)
