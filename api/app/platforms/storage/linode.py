"""Akamai Object Storage, once Linode. S3_REGION is in the host name, such as us-lax-4.
Its guide keeps the signing region at US, which is us-east-1."""

import httpx

from app.platforms import Platform
from app.platforms.storage import Storage
from app.platforms.storage.s3 import S3, Keys

PLATFORM = Platform(
    name="Akamai Object Storage",
    kind="backend",
    docs="https://techdocs.akamai.com/cloud-computing/docs/using-s3cmd-with-object-storage",
    tested="fake",
)


class Settings(Keys):
    s3_region: str


def connect(http: httpx.AsyncClient) -> Storage:
    settings = Settings.read()
    url = f"https://{settings.s3_bucket}.{settings.s3_region}.linodeobjects.com"
    return S3(PLATFORM.name, http, url, "us-east-1", settings)
