"""A Telegram bot's message to one chat. Its own settings, apart from the assistant's bot."""

from dataclasses import dataclass

import httpx
from pydantic import SecretStr

from app.platforms import Platform, PlatformSettings, call
from app.platforms.alerts import Alert, Alerter

PLATFORM = Platform(
    name="Telegram",
    kind="devops",
    docs="https://core.telegram.org/bots/api",
    tested="fake",
)


class Settings(PlatformSettings):
    telegram_alerts_bot_token: SecretStr
    telegram_alerts_chat_id: str


@dataclass(frozen=True)
class Telegram:
    http: httpx.AsyncClient
    settings: Settings

    async def raise_alert(self, alert: Alert) -> None:
        token = self.settings.telegram_alerts_bot_token.get_secret_value()
        request = self.http.build_request(
            "POST",
            f"https://api.telegram.org/bot{token}/sendMessage",
            json={"chat_id": self.settings.telegram_alerts_chat_id, "text": alert.line[:4096]},
        )
        await call(PLATFORM.name, self.http, request)


def connect(http: httpx.AsyncClient) -> Alerter:
    return Telegram(http, Settings.read())
