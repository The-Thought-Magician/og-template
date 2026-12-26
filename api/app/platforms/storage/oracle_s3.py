"""Oracle Object Storage through its Amazon S3 Compatibility API, with a Customer Secret Key."""

import httpx

from app.platforms import Platform
from app.platforms.storage import Storage
from app.platforms.storage.s3 import S3, Keys

PLATFORM = Platform(
    name="Oracle Object Storage (S3 API)",
    kind="backend",
    docs="https://docs.oracle.com/en-us/iaas/Content/Object/Tasks/s3compatibleapi.htm",
    tested="fake",
)


class Settings(Keys):
    oci_namespace: str
    s3_region: str


def connect(http: httpx.AsyncClient) -> Storage:
    settings = Settings.read()
    url = (
        f"https://{settings.oci_namespace}.compat.objectstorage.{settings.s3_region}"
        f".oci.customer-oci.com/{settings.s3_bucket}"
    )
    return S3(PLATFORM.name, http, url, settings.s3_region, settings)
