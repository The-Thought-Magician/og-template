"""Amazon S3, and the one S3 client that every S3-compatible platform here uses.

https://docs.aws.amazon.com/AmazonS3/latest/developerguide/sigv4-query-string-auth.html
https://docs.aws.amazon.com/AmazonS3/latest/userguide/VirtualHosting.html
"""

from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from urllib.parse import quote, urlencode
from xml.etree import ElementTree

import httpx
from pydantic import SecretStr

from app.platforms import Platform, PlatformError, PlatformSettings, call
from app.platforms.aws import presign_s3, sign
from app.platforms.storage import DOWNLOAD_TYPE, Info, Storage, Upload, attachment

PLATFORM = Platform(
    name="Amazon S3",
    kind="backend",
    docs="https://docs.aws.amazon.com/AmazonS3/latest/developerguide/sigv4-query-string-auth.html",
    tested="fake",
)


class Keys(PlatformSettings):
    s3_bucket: str
    s3_access_key_id: SecretStr
    s3_secret_access_key: SecretStr


class Settings(Keys):
    s3_region: str
    # Set it only for a server that is not Amazon's. The bucket is then part of the path.
    s3_endpoint: str | None = None


@dataclass(frozen=True)
class S3:
    platform: str
    http: httpx.AsyncClient
    # The bucket's own address: in its host name or as the first part of the path.
    bucket_url: str
    region: str
    settings: Keys

    def _object(self, key: str) -> str:
        return f"{self.bucket_url}/{quote(key, safe='/~')}"

    def _presign(
        self, method: str, url: str, expires: timedelta, headers: dict[str, str] | None = None
    ) -> str:
        return presign_s3(
            method,
            httpx.URL(url),
            access_key=self.settings.s3_access_key_id.get_secret_value(),
            secret_key=self.settings.s3_secret_access_key.get_secret_value(),
            region=self.region,
            when=datetime.now(UTC),
            expires=int(expires.total_seconds()),
            headers=headers,
        )

    async def _send(self, method: str, url: str) -> httpx.Response:
        headers = sign(
            method,
            httpx.URL(url),
            {},
            b"",
            access_key=self.settings.s3_access_key_id.get_secret_value(),
            secret_key=self.settings.s3_secret_access_key.get_secret_value(),
            region=self.region,
            service="s3",
            when=datetime.now(UTC),
        )
        request = self.http.build_request(method, url, headers=headers)
        return await call(self.platform, self.http, request)

    async def upload_address(
        self, key: str, size: int, content_type: str, expires: timedelta
    ) -> Upload:
        # Both are signed, so the server refuses another size or type. A browser sets the
        # length itself and does not let a page set it.
        signed = {"Content-Type": content_type, "Content-Length": str(size)}
        url = self._presign("PUT", self._object(key), expires, signed)
        return Upload(url, {"Content-Type": content_type})

    async def download_address(self, key: str, name: str, expires: timedelta) -> str:
        query = urlencode(
            {
                "response-content-disposition": attachment(name),
                "response-content-type": DOWNLOAD_TYPE,
            },
            quote_via=quote,
        )
        return self._presign("GET", f"{self._object(key)}?{query}", expires)

    async def info(self, key: str) -> Info | None:
        try:
            response = await self._send("HEAD", self._object(key))
        except PlatformError as error:
            if error.http_status == 404:
                return None
            raise
        try:
            size = int(response.headers["content-length"])
            return Info(size, response.headers["content-type"])
        except (KeyError, ValueError):
            raise PlatformError(self.platform, response.status_code, "unexpected_answer") from None

    async def delete(self, key: str) -> None:
        # S3 answers 204 for a missing object too. Some look-alikes answer 404.
        try:
            await self._send("DELETE", self._object(key))
        except PlatformError as error:
            if error.http_status != 404:
                raise

    async def keys(self, prefix: str) -> list[str]:
        found: list[str] = []
        query = {"list-type": "2", "prefix": prefix}
        while True:
            url = f"{self.bucket_url}?{urlencode(query, quote_via=quote)}"
            response = await self._send("GET", url)
            try:
                root = ElementTree.fromstring(response.content)
            except ElementTree.ParseError:
                raise PlatformError(
                    self.platform, response.status_code, "unexpected_answer"
                ) from None
            # Amazon puts a namespace on every tag and some look-alikes do not.
            found += [key.text or "" for key in root.findall("{*}Contents/{*}Key")]
            following = root.findtext("{*}NextContinuationToken")
            if not following:
                return found
            query["continuation-token"] = following


def connect(http: httpx.AsyncClient) -> Storage:
    settings = Settings.read()
    bucket = settings.s3_bucket
    url = (
        f"{settings.s3_endpoint.rstrip('/')}/{bucket}"
        if settings.s3_endpoint
        else f"https://{bucket}.s3.{settings.s3_region}.amazonaws.com"
    )
    return S3(PLATFORM.name, http, url, settings.s3_region, settings)
