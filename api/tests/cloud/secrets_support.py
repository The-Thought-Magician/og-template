"""Helpers for the secrets tests: keys made in the test, JWTs and Oracle signatures. No cloud is
called; every key is made here and is not a real one."""

import base64
import hashlib
import json
from datetime import datetime
from typing import Any

from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import padding, rsa
from fastapi import FastAPI

from app.models import CloudKey


def rsa_pair() -> tuple[rsa.RSAPrivateKey, str]:
    private = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    public = private.public_key().public_bytes(
        serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo
    )
    return private, public.decode()


def b64(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


def jwt(private: rsa.RSAPrivateKey, header: dict[str, Any], claims: dict[str, Any]) -> str:
    """An RS256 JWT, or any header the test gives."""
    head = b64(json.dumps(header).encode())
    body = b64(json.dumps(claims).encode())
    signature = private.sign(f"{head}.{body}".encode(), padding.PKCS1v15(), hashes.SHA256())
    return f"{head}.{body}.{b64(signature)}"


async def store_key(app: FastAPI, **fields: str | dict[str, Any] | None) -> None:
    async with app.state.sessions.begin() as session:
        session.add(CloudKey(**fields))


def oci_signature(private: rsa.RSAPrivateKey, lines: list[tuple[str, str]]) -> str:
    """The base64 RSA-SHA256 signature of the signing string, one line per (name, value)."""
    text = "\n".join(f"{name}: {value}" for name, value in lines).encode()
    return base64.b64encode(private.sign(text, padding.PKCS1v15(), hashes.SHA256())).decode()


def body_digest(body: bytes) -> str:
    return base64.b64encode(hashlib.sha256(body).digest()).decode()


def http_date(when: datetime) -> str:
    return when.strftime("%a, %d %b %Y %H:%M:%S GMT")
