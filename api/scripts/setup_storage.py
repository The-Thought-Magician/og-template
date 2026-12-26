"""Make the bucket, its CORS rule and a key limited to that bucket, on our RustFS.

uv run --env-file ../deploy/storage/.env python -m scripts.setup_storage

It reads the root keys from that file and the app's own S3_* settings and WEB_ORIGIN from .env.
It can be run again.
"""

import asyncio
import base64
import hashlib
import json
from datetime import UTC, datetime
from urllib.parse import urlencode
from xml.sax.saxutils import escape

import httpx
from pydantic import SecretStr

from app.platforms import PlatformError, PlatformSettings, call
from app.platforms.aws import sign


class Settings(PlatformSettings):
    rustfs_access_key: SecretStr
    rustfs_secret_key: SecretStr
    s3_endpoint: str
    s3_bucket: str
    s3_region: str = "us-east-1"
    s3_access_key_id: str
    s3_secret_access_key: SecretStr
    web_origin: str = "http://localhost:3000"


async def put(
    http: httpx.AsyncClient,
    settings: Settings,
    path: str,
    body: bytes = b"",
    headers: dict[str, str] | None = None,
) -> None:
    url = httpx.URL(f"{settings.s3_endpoint.rstrip('/')}{path}")
    sent = headers or {}
    signed = sign(
        "PUT",
        url,
        sent,
        body,
        access_key=settings.rustfs_access_key.get_secret_value(),
        secret_key=settings.rustfs_secret_key.get_secret_value(),
        region=settings.s3_region,
        service="s3",
        when=datetime.now(UTC),
    )
    await call("RustFS", http, http.build_request("PUT", url, content=body, headers=sent | signed))


async def set_up(http: httpx.AsyncClient, settings: Settings) -> None:
    bucket = settings.s3_bucket
    try:
        await put(http, settings, f"/{bucket}")
    except PlatformError as error:
        # The bucket is already there.
        if error.http_status != 409:
            raise

    cors = (
        "<CORSConfiguration><CORSRule>"
        f"<AllowedOrigin>{escape(settings.web_origin)}</AllowedOrigin>"
        "<AllowedMethod>PUT</AllowedMethod><AllowedMethod>GET</AllowedMethod>"
        "<AllowedHeader>content-type</AllowedHeader>"
        "</CORSRule></CORSConfiguration>"
    ).encode()
    md5 = base64.b64encode(hashlib.md5(cors, usedforsecurity=False).digest()).decode()
    await put(http, settings, f"/{bucket}?cors=", cors, {"Content-MD5": md5})

    name = f"app-{bucket}"
    arn = f"arn:aws:s3:::{bucket}"
    # Listing also makes a missing object answer 404 and not 403.
    statements = [
        {"Effect": "Allow", "Action": ["s3:ListBucket"], "Resource": [arn]},
        {
            "Effect": "Allow",
            "Action": ["s3:GetObject", "s3:PutObject", "s3:DeleteObject"],
            "Resource": [f"{arn}/*"],
        },
    ]
    policy = json.dumps({"Version": "2012-10-17", "Statement": statements}).encode()
    admin = "/rustfs/admin/v3"
    await put(http, settings, f"{admin}/add-canned-policy?{urlencode({'name': name})}", policy)
    user = json.dumps(
        {"secretKey": settings.s3_secret_access_key.get_secret_value(), "status": "enabled"}
    ).encode()
    key = settings.s3_access_key_id
    await put(http, settings, f"{admin}/add-user?{urlencode({'accessKey': key})}", user)
    attach = urlencode({"policyName": name, "userOrGroup": key, "isGroup": "false"})
    await put(http, settings, f"{admin}/set-user-or-group-policy?{attach}")


async def main() -> None:
    settings = Settings.read()
    async with httpx.AsyncClient(timeout=30) as http:
        await set_up(http, settings)
    print(f"The bucket {settings.s3_bucket} and its key are ready.")


if __name__ == "__main__":
    asyncio.run(main())
