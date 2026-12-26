"""Azure Blob Storage: SAS addresses for the browser, Shared Key for this server.

https://learn.microsoft.com/en-us/rest/api/storageservices/create-service-sas
https://learn.microsoft.com/en-us/rest/api/storageservices/put-blob
https://learn.microsoft.com/en-us/rest/api/storageservices/list-blobs
A SAS cannot limit the size or type of an upload, so `info` must be checked after it.
"""

from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from urllib.parse import quote, urlencode
from xml.etree import ElementTree

import httpx
from pydantic import SecretStr

from app.platforms import Platform, PlatformError, PlatformSettings, call
from app.platforms.azure import blob_sas, shared_key
from app.platforms.storage import DOWNLOAD_TYPE, Info, Storage, Upload, attachment

PLATFORM = Platform(
    name="Azure Blob Storage",
    kind="backend",
    docs="https://learn.microsoft.com/en-us/rest/api/storageservices/create-service-sas",
    tested="fake",
)


class Settings(PlatformSettings):
    azure_storage_account: str
    azure_storage_key: SecretStr
    azure_storage_container: str


@dataclass(frozen=True)
class Blobs:
    http: httpx.AsyncClient
    settings: Settings

    def _container(self) -> str:
        account = self.settings.azure_storage_account
        return f"https://{account}.blob.core.windows.net/{self.settings.azure_storage_container}"

    def _blob(self, key: str) -> str:
        return f"{self._container()}/{quote(key, safe='/~')}"

    def _sas(
        self,
        key: str,
        permissions: str,
        expires: timedelta,
        content_disposition: str = "",
        content_type: str = "",
    ) -> str:
        return blob_sas(
            httpx.URL(self._blob(key)),
            account=self.settings.azure_storage_account,
            account_key=self.settings.azure_storage_key.get_secret_value(),
            permissions=permissions,
            when=datetime.now(UTC),
            expires=expires,
            content_disposition=content_disposition,
            content_type=content_type,
        )

    async def upload_address(
        self, key: str, size: int, content_type: str, expires: timedelta
    ) -> Upload:
        headers = {"Content-Type": content_type, "x-ms-blob-type": "BlockBlob"}
        return Upload(self._sas(key, "cw", expires), headers)

    async def download_address(self, key: str, name: str, expires: timedelta) -> str:
        return self._sas(key, "r", expires, attachment(name), DOWNLOAD_TYPE)

    async def _send(
        self, method: str, url: str, headers: dict[str, str] | None = None
    ) -> httpx.Response:
        sent = headers or {}
        signed = shared_key(
            method,
            httpx.URL(url),
            sent,
            b"",
            account=self.settings.azure_storage_account,
            account_key=self.settings.azure_storage_key.get_secret_value(),
            when=datetime.now(UTC),
        )
        request = self.http.build_request(method, url, headers=sent | signed)
        return await call(PLATFORM.name, self.http, request)

    async def info(self, key: str) -> Info | None:
        try:
            response = await self._send("HEAD", self._blob(key))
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
            await self._send("DELETE", self._blob(key), {"x-ms-delete-snapshots": "include"})
        except PlatformError as error:
            if error.http_status != 404:
                raise

    async def keys(self, prefix: str) -> list[str]:
        found: list[str] = []
        query = {"restype": "container", "comp": "list", "prefix": prefix}
        while True:
            url = f"{self._container()}?{urlencode(query, quote_via=quote)}"
            response = await self._send("GET", url)
            try:
                root = ElementTree.fromstring(response.content)
            except ElementTree.ParseError:
                raise PlatformError(
                    PLATFORM.name, response.status_code, "unexpected_answer"
                ) from None
            found += [name.text or "" for name in root.findall("Blobs/Blob/Name")]
            following = root.findtext("NextMarker")
            if not following:
                return found
            query["marker"] = following


def connect(http: httpx.AsyncClient) -> Storage:
    return Blobs(http, Settings.read())
