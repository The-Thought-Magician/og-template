"""ntfy, published as JSON to the server's root address."""

from dataclasses import dataclass

import httpx
from pydantic import SecretStr

from app.platforms import Platform, PlatformSettings, call
from app.platforms.alerts import Alert, Alerter, Severity

PLATFORM = Platform(
    name="ntfy",
    kind="devops",
    docs="https://docs.ntfy.sh/publish/",
    tested="fake",
)

PRIORITIES: dict[Severity, int] = {"critical": 5, "error": 4, "warning": 3, "info": 2}


class Settings(PlatformSettings):
    ntfy_topic: str
    ntfy_url: str = "https://ntfy.sh"
    ntfy_token: SecretStr | None = None


@dataclass(frozen=True)
class Ntfy:
    http: httpx.AsyncClient
    settings: Settings

    async def raise_alert(self, alert: Alert) -> None:
        token = self.settings.ntfy_token
        request = self.http.build_request(
            "POST",
            f"{self.settings.ntfy_url.rstrip('/')}/",
            json={
                "topic": self.settings.ntfy_topic,
                "title": alert.title,
                "message": alert.text,
                "priority": PRIORITIES[alert.severity],
            },
            headers={"Authorization": f"Bearer {token.get_secret_value()}"} if token else {},
        )
        await call(PLATFORM.name, self.http, request)


def connect(http: httpx.AsyncClient) -> Alerter:
    return Ntfy(http, Settings.read())
