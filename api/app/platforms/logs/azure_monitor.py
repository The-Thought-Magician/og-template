"""Azure Monitor, through the Logs Ingestion API of a data collection rule."""

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, datetime

import httpx

from app.platforms import Platform, azure, call
from app.platforms.logs import Line, Shipper
from app.platforms.tokens import Tokens

PLATFORM = Platform(
    name="Azure Monitor Logs",
    kind="devops",
    docs="https://learn.microsoft.com/en-us/azure/azure-monitor/logs/logs-ingestion-api-overview",
    tested="fake",
)
SCOPE = "https://monitor.azure.com/.default"


class Settings(azure.Settings):
    azure_logs_endpoint: str
    azure_logs_rule_id: str
    azure_logs_stream: str


@dataclass(frozen=True)
class AzureMonitor:
    http: httpx.AsyncClient
    tokens: Tokens
    url: str

    async def send(self, lines: Sequence[Line]) -> None:
        token = await self.tokens.get(datetime.now(UTC))
        request = self.http.build_request(
            "POST",
            self.url,
            json=[{"TimeGenerated": line.time.isoformat(), **line.document} for line in lines],
            headers={"Authorization": f"Bearer {token}"},
        )
        await call(PLATFORM.name, self.http, request)


def connect(http: httpx.AsyncClient) -> Shipper:
    settings = Settings.read()
    url = (
        f"{settings.azure_logs_endpoint.rstrip('/')}/dataCollectionRules/"
        f"{settings.azure_logs_rule_id}/streams/{settings.azure_logs_stream}?api-version=2023-01-01"
    )
    return AzureMonitor(http, azure.tokens(http, settings, SCOPE), url)
