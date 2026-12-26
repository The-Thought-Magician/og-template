"""Vultr Object Storage. The host name comes from the control panel and starts with the region."""

import httpx

from app.platforms import Platform
from app.platforms.storage import Storage
from app.platforms.storage.s3 import S3, Keys

PLATFORM = Platform(
    name="Vultr Object Storage",
    kind="backend",
    docs="https://docs.vultr.com/how-to-use-vultr-object-storage-in-python",
    tested="fake",
)


class Settings(Keys):
    vultr_hostname: str


def connect(http: httpx.AsyncClient) -> Storage:
    settings = Settings.read()
    url = f"https://{settings.vultr_hostname}/{settings.s3_bucket}"
    return S3(PLATFORM.name, http, url, settings.vultr_hostname.split(".")[0], settings)
