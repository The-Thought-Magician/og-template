"""DigitalOcean Spaces. S3_REGION is the datacenter, such as nyc3. It is signed as us-east-1."""

import httpx

from app.platforms import Platform
from app.platforms.storage import Storage
from app.platforms.storage.s3 import S3, Keys

PLATFORM = Platform(
    name="DigitalOcean Spaces",
    kind="backend",
    docs="https://docs.digitalocean.com/products/spaces/how-to/use-aws-sdks/",
    tested="fake",
)


class Settings(Keys):
    s3_region: str


def connect(http: httpx.AsyncClient) -> Storage:
    settings = Settings.read()
    url = f"https://{settings.s3_bucket}.{settings.s3_region}.digitaloceanspaces.com"
    return S3(PLATFORM.name, http, url, "us-east-1", settings)
