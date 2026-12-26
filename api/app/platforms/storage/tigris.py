"""Tigris. One endpoint for every region."""

import httpx

from app.platforms import Platform
from app.platforms.storage import Storage
from app.platforms.storage.s3 import S3, Keys

PLATFORM = Platform(
    name="Tigris",
    kind="backend",
    docs="https://www.tigrisdata.com/docs/sdks/s3/aws-js-sdk/",
    tested="fake",
)


def connect(http: httpx.AsyncClient) -> Storage:
    settings = Keys.read()
    url = f"https://{settings.s3_bucket}.t3.storage.dev"
    return S3(PLATFORM.name, http, url, "auto", settings)
