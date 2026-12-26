"""Cloudflare R2. One endpoint for each account, and the region is always "auto"."""

import httpx

from app.platforms import Platform
from app.platforms.storage import Storage
from app.platforms.storage.s3 import S3, Keys

PLATFORM = Platform(
    name="Cloudflare R2",
    kind="backend",
    docs="https://developers.cloudflare.com/r2/api/s3/presigned-urls/",
    tested="fake",
)


class Settings(Keys):
    r2_account_id: str


def connect(http: httpx.AsyncClient) -> Storage:
    settings = Settings.read()
    url = f"https://{settings.r2_account_id}.r2.cloudflarestorage.com/{settings.s3_bucket}"
    return S3(PLATFORM.name, http, url, "auto", settings)
