"""Our own alerts: an email through the app's email platform. It cannot resolve."""

from dataclasses import dataclass

import httpx
from pydantic import SecretStr

from app.platforms import PlatformSettings
from app.platforms import connect as connect_platform
from app.platforms.alerts import Alert, Alerter
from app.platforms.email import Email, Sender


class Settings(PlatformSettings):
    alerts_email_to: SecretStr
    email_provider: str
    email_from: str = "noreply@localhost"


@dataclass(frozen=True)
class EmailAlerts:
    sender: Sender
    settings: Settings

    async def raise_alert(self, alert: Alert) -> None:
        await self.sender.send(
            Email(
                sender=self.settings.email_from,
                to=self.settings.alerts_email_to.get_secret_value(),
                subject=f"[{alert.severity}] {alert.title}",
                text=f"{alert.text}\n\nKey: {alert.key}",
            )
        )


def connect(http: httpx.AsyncClient) -> Alerter:
    settings = Settings.read()
    return EmailAlerts(connect_platform("email", settings.email_provider, http, Sender), settings)
