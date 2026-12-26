"""A Zulip message to one channel. The topic is the alert's title."""

from dataclasses import dataclass

import httpx
from pydantic import SecretStr

from app.platforms import Platform, PlatformSettings, basic, call
from app.platforms.alerts import Alert, Alerter

PLATFORM = Platform(
    name="Zulip",
    kind="devops",
    docs="https://zulip.com/api/send-message",
    tested="fake",
)


class Settings(PlatformSettings):
    zulip_site: str
    zulip_email: str
    zulip_api_key: SecretStr
    zulip_channel: str


@dataclass(frozen=True)
class Zulip:
    http: httpx.AsyncClient
    settings: Settings

    async def raise_alert(self, alert: Alert) -> None:
        settings = self.settings
        user = basic(settings.zulip_email, settings.zulip_api_key.get_secret_value())
        request = self.http.build_request(
            "POST",
            f"{settings.zulip_site.rstrip('/')}/api/v1/messages",
            # 60 characters is Zulip's limit for a topic.
            data={
                "type": "stream",
                "to": settings.zulip_channel,
                "topic": alert.title[:60],
                "content": alert.line,
            },
            headers={"Authorization": user},
        )
        await call(PLATFORM.name, self.http, request)


def connect(http: httpx.AsyncClient) -> Alerter:
    return Zulip(http, Settings.read())
