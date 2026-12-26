"""Google Cloud Storage with a service account: V4 signed addresses and the JSON API.

https://cloud.google.com/storage/docs/access-control/signing-urls-manually
https://cloud.google.com/storage/docs/json_api/v1/objects/get
The signed response-content-disposition and response-content-type are what Google's own
library sends: https://github.com/googleapis/google-cloud-python
"""

import hashlib
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from urllib.parse import quote

import httpx
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import padding

from app.platforms import Platform, PlatformError, call, gcp, read_answer
from app.platforms.storage import DOWNLOAD_TYPE, Info, Storage, Upload, attachment
from app.platforms.tokens import Tokens

PLATFORM = Platform(
    name="Google Cloud Storage",
    kind="backend",
    docs="https://cloud.google.com/storage/docs/access-control/signing-urls-manually",
    tested="fake",
)
SCOPE = "https://www.googleapis.com/auth/devstorage.read_write"
HOST = "storage.googleapis.com"


class Settings(gcp.Settings):
    gcs_bucket: str


def signed_url(
    method: str,
    path: str,
    headers: dict[str, str],
    query: dict[str, str],
    account: gcp.ServiceAccount,
    when: datetime,
    expires: timedelta,
) -> str:
    """Return a V4 signed address. `path` is already encoded."""
    signed = {name.lower(): value for name, value in headers.items()} | {"host": HOST}
    names = ";".join(sorted(signed))
    scope = f"{when:%Y%m%d}/auto/storage/goog4_request"
    stamp = f"{when:%Y%m%dT%H%M%SZ}"
    params = query | {
        "X-Goog-Algorithm": "GOOG4-RSA-SHA256",
        "X-Goog-Credential": f"{account.email}/{scope}",
        "X-Goog-Date": stamp,
        "X-Goog-Expires": str(int(expires.total_seconds())),
        "X-Goog-SignedHeaders": names,
    }
    ordered = "&".join(
        f"{quote(name, safe='')}={quote(value, safe='')}" for name, value in sorted(params.items())
    )
    lines = "".join(f"{name}:{signed[name]}\n" for name in sorted(signed))
    request = "\n".join([method, path, ordered, lines, names, "UNSIGNED-PAYLOAD"])
    message = "\n".join(
        ["GOOG4-RSA-SHA256", stamp, scope, hashlib.sha256(request.encode()).hexdigest()]
    )
    signature = account.private_key.sign(message.encode(), padding.PKCS1v15(), hashes.SHA256())
    return f"https://{HOST}{path}?{ordered}&X-Goog-Signature={signature.hex()}"


@dataclass(frozen=True)
class Gcs:
    http: httpx.AsyncClient
    bucket: str
    account: gcp.ServiceAccount
    tokens: Tokens

    def _signed(
        self,
        method: str,
        key: str,
        headers: dict[str, str],
        query: dict[str, str],
        expires: timedelta,
    ) -> str:
        path = f"/{self.bucket}/{quote(key, safe='/~')}"
        return signed_url(method, path, headers, query, self.account, datetime.now(UTC), expires)

    async def upload_address(
        self, key: str, size: int, content_type: str, expires: timedelta
    ) -> Upload:
        # Cloud Storage refuses a body outside the range, so this holds the size exactly.
        headers = {"Content-Type": content_type, "x-goog-content-length-range": f"{size},{size}"}
        return Upload(self._signed("PUT", key, headers, {}, expires), headers)

    async def download_address(self, key: str, name: str, expires: timedelta) -> str:
        query = {
            "response-content-disposition": attachment(name),
            "response-content-type": DOWNLOAD_TYPE,
        }
        return self._signed("GET", key, {}, query, expires)

    async def _send(self, method: str, path: str) -> httpx.Response:
        token = await self.tokens.get(datetime.now(UTC))
        request = self.http.build_request(
            method,
            f"https://{HOST}/storage/v1/b/{self.bucket}/o{path}",
            headers={"Authorization": f"Bearer {token}"},
        )
        return await call(PLATFORM.name, self.http, request)

    async def info(self, key: str) -> Info | None:
        try:
            response = await self._send("GET", f"/{quote(key, safe='')}")
        except PlatformError as error:
            if error.http_status == 404:
                return None
            raise
        size = read_answer(PLATFORM.name, response, "size")
        content_type = read_answer(PLATFORM.name, response, "contentType")
        try:
            return Info(int(str(size)), str(content_type))
        except ValueError:
            raise PlatformError(PLATFORM.name, response.status_code, "unexpected_answer") from None

    async def delete(self, key: str) -> None:
        try:
            await self._send("DELETE", f"/{quote(key, safe='')}")
        except PlatformError as error:
            if error.http_status != 404:
                raise

    async def keys(self, prefix: str) -> list[str]:
        found: list[str] = []
        query = f"?prefix={quote(prefix, safe='')}"
        while True:
            response = await self._send("GET", query)
            try:
                body = response.json()
                found += [str(item["name"]) for item in body.get("items", [])]
                following = body.get("nextPageToken")
            except (ValueError, KeyError, TypeError, AttributeError):
                raise PlatformError(
                    PLATFORM.name, response.status_code, "unexpected_answer"
                ) from None
            if not following:
                return found
            query = f"?prefix={quote(prefix, safe='')}&pageToken={quote(following, safe='')}"


def connect(http: httpx.AsyncClient) -> Storage:
    settings = Settings.read()
    account = gcp.read_account(settings.google_application_credentials)
    return Gcs(http, settings.gcs_bucket, account, gcp.tokens(http, settings, SCOPE))
