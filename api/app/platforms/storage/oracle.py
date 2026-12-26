"""Oracle Object Storage with pre-authenticated requests and signed API calls.

https://docs.oracle.com/en-us/iaas/Content/Object/Tasks/usingpreauthenticatedrequests.htm
Request and response fields are those of Oracle's SDK: https://github.com/oracle/oci-go-sdk
An upload request cannot limit the size or type, so `info` must be checked after it.
"""

import json
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from urllib.parse import quote, urlencode

import httpx
from cryptography.hazmat.primitives.asymmetric import rsa
from pydantic import SecretStr

from app.platforms import Platform, PlatformError, PlatformSettings, call, read_answer
from app.platforms.oracle import read_key, sign
from app.platforms.storage import DOWNLOAD_TYPE, Info, Storage, Upload, attachment

PLATFORM = Platform(
    name="Oracle Object Storage",
    kind="backend",
    docs="https://docs.oracle.com/en-us/iaas/Content/Object/Tasks/usingpreauthenticatedrequests.htm",
    tested="fake",
)


class Settings(PlatformSettings):
    oci_region: str
    oci_namespace: str
    oci_bucket: str
    oci_tenancy_id: str
    oci_user_id: str
    oci_key_fingerprint: str
    oci_private_key_file: str
    oci_private_key_passphrase: SecretStr | None = None


@dataclass(frozen=True)
class ObjectStorage:
    http: httpx.AsyncClient
    settings: Settings
    private_key: rsa.RSAPrivateKey = field(repr=False)

    def _host(self) -> str:
        return f"https://objectstorage.{self.settings.oci_region}.oraclecloud.com"

    def _bucket(self) -> str:
        namespace, bucket = self.settings.oci_namespace, self.settings.oci_bucket
        return f"{self._host()}/n/{namespace}/b/{bucket}"

    def _object(self, key: str) -> str:
        return f"{self._bucket()}/o/{quote(key, safe='')}"

    async def _send(self, method: str, url: str, body: bytes = b"") -> httpx.Response:
        settings = self.settings
        headers = sign(
            method,
            httpx.URL(url),
            {},
            body,
            key_id=f"{settings.oci_tenancy_id}/{settings.oci_user_id}/"
            f"{settings.oci_key_fingerprint}",
            private_key=self.private_key,
            when=datetime.now(UTC),
        )
        request = self.http.build_request(method, url, content=body or None, headers=headers)
        return await call(PLATFORM.name, self.http, request)

    async def _access(self, key: str, access_type: str, expires: timedelta) -> str:
        body = json.dumps(
            {
                "name": f"app {access_type}",
                "objectName": key,
                "accessType": access_type,
                "timeExpires": f"{datetime.now(UTC) + expires:%Y-%m-%dT%H:%M:%SZ}",
            }
        ).encode()
        response = await self._send("POST", f"{self._bucket()}/p", body)
        return self._host() + str(read_answer(PLATFORM.name, response, "accessUri"))

    async def upload_address(
        self, key: str, size: int, content_type: str, expires: timedelta
    ) -> Upload:
        url = await self._access(key, "ObjectWrite", expires)
        return Upload(url, {"Content-Type": content_type})

    async def download_address(self, key: str, name: str, expires: timedelta) -> str:
        url = await self._access(key, "ObjectRead", expires)
        query = urlencode(
            {
                "httpResponseContentDisposition": attachment(name),
                "httpResponseContentType": DOWNLOAD_TYPE,
            },
            quote_via=quote,
        )
        return f"{url}?{query}"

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
            raise PlatformError(PLATFORM.name, response.status_code, "unexpected_answer") from None

    async def delete(self, key: str) -> None:
        try:
            await self._send("DELETE", self._object(key))
        except PlatformError as error:
            if error.http_status != 404:
                raise

    async def keys(self, prefix: str) -> list[str]:
        found: list[str] = []
        query = {"prefix": prefix}
        while True:
            url = f"{self._bucket()}/o?{urlencode(query, quote_via=quote)}"
            response = await self._send("GET", url)
            try:
                body = response.json()
                found += [str(item["name"]) for item in body["objects"]]
                following = body.get("nextStartWith")
            except (ValueError, KeyError, TypeError, AttributeError):
                raise PlatformError(
                    PLATFORM.name, response.status_code, "unexpected_answer"
                ) from None
            if not following:
                return found
            query["start"] = following


def connect(http: httpx.AsyncClient) -> Storage:
    settings = Settings.read()
    passphrase = settings.oci_private_key_passphrase
    key = read_key(
        settings.oci_private_key_file, passphrase.get_secret_value() if passphrase else None
    )
    return ObjectStorage(http, settings, key)
