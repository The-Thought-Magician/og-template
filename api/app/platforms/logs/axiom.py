"""Axiom, through its OTLP address."""

import httpx
from pydantic import SecretStr

from app.platforms import Platform, PlatformSettings
from app.platforms.logs import Shipper
from app.platforms.logs.otlp import Otlp

PLATFORM = Platform(
    name="Axiom",
    kind="devops",
    docs="https://axiom.co/docs/send-data/opentelemetry",
    tested="fake",
)


class Settings(PlatformSettings):
    axiom_token: SecretStr
    axiom_dataset: str
    axiom_domain: str = "api.axiom.co"


def connect(http: httpx.AsyncClient) -> Shipper:
    settings = Settings.read()
    headers = {
        "Authorization": f"Bearer {settings.axiom_token.get_secret_value()}",
        "X-Axiom-Dataset": settings.axiom_dataset,
    }
    return Otlp(PLATFORM.name, http, f"https://{settings.axiom_domain}/v1/logs", headers)
