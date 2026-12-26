"""HashiCorp Vault, KV version 2. OpenBao speaks the same API, so openbao.py uses `Kv` too.

A secret there holds several fields. `path#field` reads one, and `path` alone reads "value".
`names` lists the top level of the mount, where a name ending in "/" is a folder.
"""

from dataclasses import dataclass
from urllib.parse import quote

import httpx
from pydantic import SecretStr

from app.platforms import Platform, PlatformError, PlatformSettings, call, read_answer
from app.platforms.secrets import Secrets

PLATFORM = Platform(
    name="HashiCorp Vault",
    kind="devops",
    docs="https://developer.hashicorp.com/vault/api-docs/secret/kv/kv-v2",
    tested="fake",
)


class Settings(PlatformSettings):
    vault_addr: str
    vault_token: SecretStr
    vault_mount: str = "secret"


@dataclass(frozen=True)
class Kv:
    platform: str
    http: httpx.AsyncClient
    address: str
    token: SecretStr
    mount: str

    async def _send(self, method: str, path: str) -> httpx.Response:
        request = self.http.build_request(
            method,
            f"{self.address.rstrip('/')}/v1/{self.mount}/{path}",
            headers={"X-Vault-Token": self.token.get_secret_value()},
        )
        return await call(self.platform, self.http, request)

    async def read(self, name: str) -> str:
        path, _, field = name.partition("#")
        response = await self._send("GET", f"data/{quote(path)}")
        fields = read_answer(self.platform, response, "data", "data")
        value = fields.get(field or "value") if isinstance(fields, dict) else None
        if not isinstance(value, str):
            raise PlatformError(self.platform, response.status_code, "no_such_field")
        return value

    async def names(self) -> list[str]:
        response = await self._send("LIST", "metadata/")
        keys = read_answer(self.platform, response, "data", "keys")
        if not isinstance(keys, list):
            raise PlatformError(self.platform, response.status_code, "unexpected_answer")
        return [str(key) for key in keys]


def connect(http: httpx.AsyncClient) -> Secrets:
    settings = Settings.read()
    return Kv(PLATFORM.name, http, settings.vault_addr, settings.vault_token, settings.vault_mount)
