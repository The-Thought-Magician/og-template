"""Helpers of the Identity Platform call tests: the admin's key and bearer token, the project's key
and the small bodies the calls send. No cloud is called."""

import base64
import json
from datetime import UTC, datetime
from typing import Any

import httpx
import pytest
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import padding, rsa
from fastapi import FastAPI

from app.cloud import tokens as cloud_tokens
from app.models import CloudKey

from .conftest import SECRET

PROJECT = "p1"
SERVICE = "svc@test.example"
PASSWORD = "correct horse battery"


def b64(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


def message(response: httpx.Response) -> str:
    return str(response.json()["error"]["message"])


def turn_on(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("IDENTITY_GOOGLE_ENABLED", "true")
    monkeypatch.setenv("IDENTITY_GOOGLE_EMAIL", "false")


def service_key() -> rsa.RSAPrivateKey:
    return rsa.generate_private_key(public_exponent=65537, key_size=2048)


def signed_jwt(key: rsa.RSAPrivateKey, claims: dict[str, Any]) -> str:
    header = b64(json.dumps({"alg": "RS256", "typ": "JWT"}).encode())
    body = b64(json.dumps(claims).encode())
    signature = key.sign(f"{header}.{body}".encode(), padding.PKCS1v15(), hashes.SHA256())
    return f"{header}.{body}.{b64(signature)}"


async def admin_headers(cloud: FastAPI, key: rsa.RSAPrivateKey) -> dict[str, str]:
    """A Google key with the prefix `p`, so it covers the project `p1`, and its bearer token."""
    pem = (
        key.public_key()
        .public_bytes(serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo)
        .decode()
    )
    key_id = "google-identity-test"
    async with cloud.state.sessions.begin() as session:
        session.add(
            CloudKey(
                id=key_id,
                cloud="google",
                public_key=pem,
                identity_prefix="p",
                settings={"client_email": SERVICE, "project_id": "local"},
            )
        )
    token = cloud_tokens.issue(SECRET, "google", {"key": key_id}, datetime.now(UTC))
    return {"Authorization": f"Bearer {token}"}


async def project_key(web: httpx.AsyncClient, admin: dict[str, str]) -> str:
    response = await web.post(
        f"/v2/projects/{PROJECT}/identityPlatform:initializeAuth", headers=admin, json={}
    )
    assert response.status_code == 200, response.text
    return str(response.json()["apiKey"])
