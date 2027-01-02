"""Helpers of the Oracle IAM call tests: the settings with the service on, the admin key and a
client that signs each call the way the official client does. No cloud is called."""

import json
from dataclasses import dataclass
from datetime import UTC, datetime

import httpx
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from fastapi import FastAPI
from pydantic import SecretStr

from app.cloud.identity.settings_oracle import IdentityOracleSettings
from app.config import Settings

from .conftest import SECRET
from .secrets_support import body_digest, http_date, oci_signature, rsa_pair, store_key

TENANCY = "ocid1.tenancy.oc1..aaaa"
ADMIN_USER = "ocid1.user.oc1..admin"
FINGERPRINT = "aa:bb:cc:dd:ee:ff:00:11:22:33:44:55:66:77:88:99"
ADMIN_KEY = f"{TENANCY}/{ADMIN_USER}/{FINGERPRINT}"


def with_identity_on(settings: Settings) -> Settings:
    """The settings of the calls, with the Oracle service switched on and a small lock limit."""
    identity = IdentityOracleSettings(enabled=True, lock_failures=3, lock_minutes=15)
    return settings.model_copy(
        update={
            "cloud_secret": SecretStr(SECRET),
            "identity_oracle": identity,
            "identity_enabled": True,
        }
    )


@dataclass
class Api:
    http: httpx.AsyncClient
    private: rsa.RSAPrivateKey
    key: str

    async def send(
        self, method: str, path: str, body: object = None, *, query: str = ""
    ) -> httpx.Response:
        raw = b"" if body is None else json.dumps(body).encode()
        target = path + (f"?{query}" if query else "")
        sent = signed(self.private, self.key, method, target, raw)
        return await self.http.request(method, target, content=raw, headers=sent)


def signed(
    private: rsa.RSAPrivateKey, key: str, method: str, target: str, body: bytes
) -> dict[str, str]:
    values = {"date": http_date(datetime.now(UTC)), "host": "test"}
    names = ["(request-target)", "date", "host"]
    if method in ("POST", "PUT", "PATCH"):
        values |= {
            "content-length": str(len(body)),
            "content-type": "application/json",
            "x-content-sha256": body_digest(body),
        }
        names += ["content-length", "content-type", "x-content-sha256"]
    lines = [("(request-target)", f"{method.lower()} {target}")]
    lines += [(name, values[name]) for name in names[1:]]
    params = (
        f'version="1",keyId="{key}",algorithm="rsa-sha256",headers="{" ".join(names)}",'
        f'signature="{oci_signature(private, lines)}"'
    )
    return values | {"authorization": f"Signature {params}"}


def public_pem(private: rsa.RSAPrivateKey) -> str:
    return (
        private.public_key()
        .public_bytes(serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo)
        .decode()
    )


async def make_admin(cloud: FastAPI, http: httpx.AsyncClient) -> Api:
    """The admin key: its names start with `app-`, so it may make users named so."""
    private, public = rsa_pair()
    await store_key(cloud, id=ADMIN_KEY, cloud="oracle", public_key=public, identity_prefix="app-")
    return Api(http, private, ADMIN_KEY)


def path(*parts: str) -> str:
    return "/".join(["/20160918", *parts])


async def make_user(admin: Api, name: str = "app-ann") -> str:
    reply = await admin.send("POST", path("users"), {"compartmentId": TENANCY, "name": name})
    assert reply.status_code == 200, reply.text
    return str(reply.json()["id"])


async def make_key(cloud: FastAPI, http: httpx.AsyncClient, number: int, prefix: str | None) -> Api:
    """Another signing key of the same tenancy, with its own identity prefix (None: no names)."""
    private, public = rsa_pair()
    key = f"{TENANCY}/ocid1.user.oc1..{number}/fingerprint-{number}"
    await store_key(cloud, id=key, cloud="oracle", public_key=public, identity_prefix=prefix)
    return Api(http, private, key)
