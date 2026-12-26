"""Grafana Cloud, through its OTLP gateway."""

import httpx
from pydantic import SecretStr

from app.platforms import Platform, PlatformSettings, basic
from app.platforms.logs import Shipper
from app.platforms.logs.otlp import Otlp

PLATFORM = Platform(
    name="Grafana Cloud",
    kind="devops",
    docs="https://grafana.com/docs/grafana-cloud/send-data/otlp/send-data-otlp/",
    tested="fake",
)


class Settings(PlatformSettings):
    grafana_cloud_otlp_endpoint: str
    grafana_cloud_instance_id: str
    grafana_cloud_token: SecretStr


def connect(http: httpx.AsyncClient) -> Shipper:
    settings = Settings.read()
    token = settings.grafana_cloud_token.get_secret_value()
    headers = {"Authorization": basic(settings.grafana_cloud_instance_id, token)}
    url = f"{settings.grafana_cloud_otlp_endpoint.rstrip('/')}/v1/logs"
    return Otlp(PLATFORM.name, http, url, headers)
