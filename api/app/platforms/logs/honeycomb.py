"""Honeycomb, through its OTLP address. US accounts."""

import httpx
from pydantic import SecretStr

from app.platforms import Platform, PlatformSettings
from app.platforms.logs import Shipper
from app.platforms.logs.otlp import Otlp

PLATFORM = Platform(
    name="Honeycomb",
    kind="devops",
    docs="https://docs.honeycomb.io/send-data/opentelemetry/",
    tested="fake",
)


class Settings(PlatformSettings):
    honeycomb_api_key: SecretStr


def connect(http: httpx.AsyncClient) -> Shipper:
    settings = Settings.read()
    headers = {"x-honeycomb-team": settings.honeycomb_api_key.get_secret_value()}
    return Otlp(PLATFORM.name, http, "https://api.honeycomb.io/v1/logs", headers)
