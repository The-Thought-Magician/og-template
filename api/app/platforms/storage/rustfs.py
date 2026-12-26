"""RustFS, our own storage in Docker (deploy/storage). The bucket is part of the path."""

import httpx

from app.platforms import Platform
from app.platforms.storage import Storage
from app.platforms.storage.s3 import S3, Keys

PLATFORM = Platform(
    name="RustFS",
    kind="backend",
    docs="https://docs.rustfs.com/developer/sdk/javascript",
    tested="live",
)


class Settings(Keys):
    s3_endpoint: str
    s3_region: str = "us-east-1"


def connect(http: httpx.AsyncClient) -> Storage:
    settings = Settings.read()
    url = f"{settings.s3_endpoint.rstrip('/')}/{settings.s3_bucket}"
    return S3(PLATFORM.name, http, url, settings.s3_region, settings)
