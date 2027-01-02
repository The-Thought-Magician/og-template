"""Clients of the Azure data services through the HTTP door, shared by the Azure data tests.

`Table` signs calls the way the Azure Tables SDK does (Shared Key, or a link); `Master` signs them
the way the Cosmos SDK does (a master key). Both clients call the app in memory: no network and no
container is used, and the database is the test database.
"""

import base64
import hashlib
import hmac
import json
from datetime import UTC, datetime
from email.utils import format_datetime
from urllib.parse import quote

import httpx
from fastapi import FastAPI

from app.cloud.data import azure_auth, azure_cosmos_auth, azure_keys
from app.cloud.data.azure_cosmos_auth import resource_of
from app.config import Settings

ACCOUNT = "sasacct"
JSON_ACCEPT = "application/json;odata=nometadata"
COSMOS_QUERY = {"content-type": "application/query+json", "x-ms-documentdb-isquery": "True"}


class Table:
    """A client of the server for one account: Shared Key calls, and calls with a link."""

    def __init__(self, http: httpx.AsyncClient, raw: bytes, account: str = ACCOUNT) -> None:
        self.http = http
        self.raw = raw
        self.account = account

    def _base(self) -> dict[str, str]:
        x_date = format_datetime(datetime.now(UTC), usegmt=True)
        return {
            "x-ms-date": x_date,
            "x-ms-version": "2019-02-02",
            "dataserviceversion": "3.0",
            "accept": JSON_ACCEPT,
        }

    async def shared(
        self,
        method: str,
        path: str,
        body: object = None,
        query: str = "",
        text: str | bytes | None = None,
        extra: dict[str, str] | None = None,
    ) -> httpx.Response:
        headers = self._base() | (extra or {})
        if "/Tables('" in path:
            # The official client deletes a table with no dataserviceversion header.
            del headers["dataserviceversion"]
        content = text.encode() if isinstance(text, str) else (text or b"")
        if body is not None:
            content = json.dumps(body).encode()
            headers["content-type"] = "application/json"
        signed = azure_auth.string_to_sign(method, path, query, headers, self.account)
        mac = hmac.new(self.raw, signed.encode(), hashlib.sha256).digest()
        headers["authorization"] = f"SharedKey {self.account}:{base64.b64encode(mac).decode()}"
        url = path + (f"?{query}" if query else "")
        return await self.http.request(method, url, content=content, headers=headers)

    async def link(
        self,
        method: str,
        path: str,
        fields: dict[str, str],
        body: object = None,
        extra: dict[str, str] | None = None,
    ) -> httpx.Response:
        query = "&".join(f"{name}={quote(value, safe='')}" for name, value in fields.items())
        headers = self._base() | (extra or {})
        content = b""
        if body is not None:
            content = json.dumps(body).encode()
            headers["content-type"] = "application/json"
        url = f"{path}?{query}"
        return await self.http.request(method, url, content=content, headers=headers)

    def sign(self, table_name: str, **fields: str) -> dict[str, str]:
        """A link over the given fields (sp, st, se, si, sip, spr, spk, srk, epk, erk, sv)."""
        values = {"sv": "2018-03-28", **fields, "tn": table_name}
        text = "\n".join(
            [
                values.get("sp", ""),
                values.get("st", ""),
                values.get("se", ""),
                f"/table/{self.account}/{table_name.lower()}",
                values.get("si", ""),
                values.get("sip", ""),
                values.get("spr", ""),
                values.get("sv", ""),
                values.get("spk", ""),
                values.get("srk", ""),
                values.get("epk", ""),
                values.get("erk", ""),
            ]
        )
        mac = hmac.new(self.raw, text.encode(), hashlib.sha256).digest()
        return values | {"sig": base64.b64encode(mac).decode()}


class Master:
    """A client signed with the master key, as the Cosmos SDK signs its calls."""

    def __init__(self, http: httpx.AsyncClient, key: bytes, account: str) -> None:
        self.http = http
        self.key = key
        self.account = account

    async def send(
        self,
        method: str,
        path: str,
        rtype: str,
        link: str,
        body: object = None,
        extra: dict[str, str] | None = None,
    ) -> httpx.Response:
        x_date = format_datetime(datetime.now(UTC), usegmt=True)
        sig = azure_cosmos_auth.master_signature(self.key, method, rtype, link, x_date, "")
        headers = {
            "host": f"{self.account}.documents.azure.com",
            "x-ms-date": x_date,
            "x-ms-version": "2018-12-31",
            "authorization": quote(f"type=master&ver=1.0&sig={sig}", safe=""),
        }
        content = b""
        if isinstance(body, bytes):
            content = body
        elif body is not None:
            content = json.dumps(body).encode()
            headers["content-type"] = "application/json"
        headers |= extra or {}
        return await self.http.request(method, path, content=content, headers=headers)

    async def call(
        self,
        method: str,
        path: str,
        body: object = None,
        extra: dict[str, str] | None = None,
    ) -> httpx.Response:
        """A call whose signature covers the resource the SDK would sign for this path."""
        rtype, link = resource_of(path)
        return await self.send(method, path, rtype, link, body, extra)


def door(cloud: FastAPI) -> httpx.AsyncClient:
    """An HTTP client that calls the app in memory. Use it in an `async with`."""
    return httpx.AsyncClient(transport=httpx.ASGITransport(cloud), base_url="http://test")


async def table_key(cloud: FastAPI, settings: Settings, account: str, prefix: str = "") -> bytes:
    """Switches Table Storage on for an account, and returns the account key."""
    async with cloud.state.sessions.begin() as session:
        text = await azure_keys.make_tables(session, settings, account, prefix)
    assert text is not None
    return base64.b64decode(text)


async def cosmos_key(cloud: FastAPI, settings: Settings, account: str, prefix: str = "") -> bytes:
    """Makes a Cosmos master key for an account, and returns it."""
    async with cloud.state.sessions.begin() as session:
        text = await azure_keys.make_cosmos(session, settings, account, prefix)
    return base64.b64decode(text)
