"""Google Cloud Storage through its XML API, with HMAC keys."""

import httpx

from app.platforms import Platform
from app.platforms.storage import Storage
from app.platforms.storage.s3 import S3, Keys

PLATFORM = Platform(
    name="Google Cloud Storage (S3 API)",
    kind="backend",
    docs="https://cloud.google.com/storage/docs/aws-simple-migration",
    tested="fake",
)


def connect(http: httpx.AsyncClient) -> Storage:
    settings = Keys.read()
    url = f"https://storage.googleapis.com/{settings.s3_bucket}"
    return S3(PLATFORM.name, http, url, "auto", settings)
