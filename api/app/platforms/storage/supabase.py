"""Supabase Storage through its S3 endpoint. The bucket is part of the path."""

import httpx

from app.platforms import Platform
from app.platforms.storage import Storage
from app.platforms.storage.s3 import S3, Keys

PLATFORM = Platform(
    name="Supabase Storage",
    kind="backend",
    docs="https://supabase.com/docs/guides/storage/s3/authentication",
    tested="fake",
)


class Settings(Keys):
    supabase_project_ref: str
    s3_region: str


def connect(http: httpx.AsyncClient) -> Storage:
    settings = Settings.read()
    url = (
        f"https://{settings.supabase_project_ref}.storage.supabase.co"
        f"/storage/v1/s3/{settings.s3_bucket}"
    )
    return S3(PLATFORM.name, http, url, settings.s3_region, settings)
