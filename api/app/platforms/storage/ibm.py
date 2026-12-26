"""IBM Cloud Object Storage, with HMAC credentials."""

import httpx

from app.platforms import Platform
from app.platforms.storage import Storage
from app.platforms.storage.s3 import S3, Keys

PLATFORM = Platform(
    name="IBM Cloud Object Storage",
    kind="backend",
    docs="https://cloud.ibm.com/docs/cloud-object-storage?topic=cloud-object-storage-presign-url",
    tested="fake",
)


class Settings(Keys):
    s3_region: str


def connect(http: httpx.AsyncClient) -> Storage:
    settings = Settings.read()
    url = (
        f"https://s3.{settings.s3_region}.cloud-object-storage.appdomain.cloud/{settings.s3_bucket}"
    )
    return S3(PLATFORM.name, http, url, settings.s3_region, settings)
