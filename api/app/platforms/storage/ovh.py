"""OVHcloud Object Storage."""

import httpx

from app.platforms import Platform
from app.platforms.storage import Storage
from app.platforms.storage.s3 import S3, Keys

PLATFORM = Platform(
    name="OVHcloud Object Storage",
    kind="backend",
    docs="https://docs.ovhcloud.com/en/guides/storage-and-backup/object-storage/s3-location",
    tested="fake",
)


class Settings(Keys):
    s3_region: str


def connect(http: httpx.AsyncClient) -> Storage:
    settings = Settings.read()
    url = f"https://{settings.s3_bucket}.s3.{settings.s3_region}.io.cloud.ovh.net"
    return S3(PLATFORM.name, http, url, settings.s3_region, settings)
