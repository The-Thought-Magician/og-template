"""OpenBao, our own secrets server, in deploy/secrets/. Its KV API is Vault's, see vault.py."""

import httpx
from pydantic import SecretStr

from app.platforms import Platform, PlatformSettings
from app.platforms.secrets import Secrets
from app.platforms.secrets.vault import Kv

PLATFORM = Platform(
    name="OpenBao",
    kind="devops",
    docs="https://openbao.org/docs/api/secret/kv/kv-v2/",
    tested="live",
)


class Settings(PlatformSettings):
    openbao_addr: str
    openbao_token: SecretStr
    openbao_mount: str = "secret"


def connect(http: httpx.AsyncClient) -> Secrets:
    settings = Settings.read()
    return Kv(
        PLATFORM.name, http, settings.openbao_addr, settings.openbao_token, settings.openbao_mount
    )
