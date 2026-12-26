"""Backblaze B2 through its S3-compatible API."""

import httpx

from app.platforms import Platform
from app.platforms.storage import Storage
from app.platforms.storage.s3 import S3, Keys

PLATFORM = Platform(
    name="Backblaze B2",
    kind="backend",
    docs="https://www.backblaze.com/docs/cloud-storage-call-the-s3-compatible-api",
    tested="fake",
)


class Settings(Keys):
    s3_region: str


def connect(http: httpx.AsyncClient) -> Storage:
    settings = Settings.read()
    url = f"https://s3.{settings.s3_region}.backblazeb2.com/{settings.s3_bucket}"
    return S3(PLATFORM.name, http, url, settings.s3_region, settings)
