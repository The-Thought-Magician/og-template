"""New Relic, through its OTLP address."""

import httpx
from pydantic import SecretStr

from app.platforms import Platform, PlatformSettings
from app.platforms.logs import Shipper
from app.platforms.logs.otlp import Otlp

PLATFORM = Platform(
    name="New Relic",
    kind="devops",
    docs="https://docs.newrelic.com/docs/opentelemetry/best-practices/opentelemetry-otlp/",
    tested="fake",
)


class Settings(PlatformSettings):
    new_relic_license_key: SecretStr
    new_relic_otlp_url: str = "https://otlp.nr-data.net"


def connect(http: httpx.AsyncClient) -> Shipper:
    settings = Settings.read()
    headers = {"api-key": settings.new_relic_license_key.get_secret_value()}
    url = f"{settings.new_relic_otlp_url.rstrip('/')}/v1/logs"
    return Otlp(PLATFORM.name, http, url, headers)
