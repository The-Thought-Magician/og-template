"""Hetzner Object Storage. S3_REGION is the location, such as fsn1."""

import httpx

from app.platforms import Platform
from app.platforms.storage import Storage
from app.platforms.storage.s3 import S3, Keys

PLATFORM = Platform(
    name="Hetzner Object Storage",
    kind="backend",
    docs="https://docs.hetzner.com/storage/object-storage/getting-started/using-s3-api-tools",
    tested="fake",
)


class Settings(Keys):
    s3_region: str


def connect(http: httpx.AsyncClient) -> Storage:
    settings = Settings.read()
    url = f"https://{settings.s3_bucket}.{settings.s3_region}.your-objectstorage.com"
    return S3(PLATFORM.name, http, url, settings.s3_region, settings)
