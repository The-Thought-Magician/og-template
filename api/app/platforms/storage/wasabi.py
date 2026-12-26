"""Wasabi. Each region has its own service URL."""

import httpx

from app.platforms import Platform
from app.platforms.storage import Storage
from app.platforms.storage.s3 import S3, Keys

PLATFORM = Platform(
    name="Wasabi",
    kind="backend",
    docs="https://docs.wasabi.com/docs/what-are-the-service-urls-for-wasabis-different-storage-regions",
    tested="fake",
)


class Settings(Keys):
    s3_region: str


def connect(http: httpx.AsyncClient) -> Storage:
    settings = Settings.read()
    url = f"https://{settings.s3_bucket}.s3.{settings.s3_region}.wasabisys.com"
    return S3(PLATFORM.name, http, url, settings.s3_region, settings)
