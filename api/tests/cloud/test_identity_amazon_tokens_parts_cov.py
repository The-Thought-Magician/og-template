"""The ways a Cognito token is read and checked before its signature is trusted: its parts, its
JSON, its times, and the kind of key a pool holds. The token checks are sent over the server as a
GetUser with the token; the key kinds no pool can hold are checked on the module directly."""

import base64
import json
from datetime import UTC, datetime
from typing import Any

import httpx
import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ec
from fastapi import FastAPI

from app.cloud.auth import box, server_secret
from app.cloud.identity.amazon_auth import key_of
from app.cloud.identity.amazon_tokens import PoolKey, TokenRefused, jwk, peek, sign, verify
from app.cloud.identity.tables_amazon import CognitoPool
from app.config import Settings

from .conftest import SECRET, Aws
from .test_identity_amazon_api import aws, pool_and_client, user_call  # noqa: F401


def refusal_of(out: httpx.Response, status: int, code: str) -> str:
    assert out.status_code == status, out.text
    assert out.json()["__type"] == code
    return str(out.json()["message"])


def b64(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


def part_of(value: object) -> str:
    return b64(json.dumps(value).encode())


async def signed_with_pool_key(
    cloud: FastAPI, settings: Settings, pool_id: str, claims: dict[str, Any]
) -> str:
    """A token that the pool's own key really signs, with whatever claims the test gives."""
    async with cloud.state.sessions.begin() as session:
        pool = await session.get(CognitoPool, pool_id)
        assert pool is not None
        return sign(server_secret(settings), key_of(pool), claims)


def ec_pair() -> tuple[bytes, str]:
    """An elliptic-curve key, which no pool holds: its private PEM and its public PEM."""
    private = ec.generate_private_key(ec.SECP256R1())
    pem = private.private_bytes(
        serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()
    )
    public = private.public_key().public_bytes(
        serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo
    )
    return pem, public.decode()


async def test_a_token_with_a_part_that_is_not_ascii_is_refused_as_unreadable(aws: Aws) -> None:
    out = await user_call(aws, "GetUser", {"AccessToken": "é.é.é"})
    message = refusal_of(out, 400, "NotAuthorizedException")
    assert message == "The token's contents cannot be read."


async def test_a_token_whose_body_is_not_a_json_object_is_refused_as_unreadable(aws: Aws) -> None:
    token = f"{part_of({})}.{part_of([])}.{b64(b'no-signature')}"
    out = await user_call(aws, "GetUser", {"AccessToken": token})
    message = refusal_of(out, 400, "NotAuthorizedException")
    assert message == "The token's contents cannot be read."


async def test_a_token_of_two_parts_is_refused_as_not_in_the_server_form(aws: Aws) -> None:
    out = await user_call(aws, "GetUser", {"AccessToken": "two.parts"})
    message = refusal_of(out, 400, "NotAuthorizedException")
    assert message == "The token is not in the form this server gives out."


async def test_a_token_with_an_empty_header_is_refused_as_not_in_the_server_form(aws: Aws) -> None:
    pool_id, _ = await pool_and_client(aws)
    iss = f"https://cognito-idp.us-east-1.amazonaws.com/{pool_id}"
    token = f".{part_of({'iss': iss})}.{b64(b'no-signature')}"
    out = await user_call(aws, "GetUser", {"AccessToken": token})
    message = refusal_of(out, 400, "NotAuthorizedException")
    assert message == "The token is not in the form this server gives out."


async def test_a_signed_token_whose_times_are_not_numbers_is_refused_with_the_reason(
    aws: Aws, cloud: FastAPI, cloud_settings: Settings
) -> None:
    pool_id, _ = await pool_and_client(aws)
    iss = f"https://cognito-idp.us-east-1.amazonaws.com/{pool_id}"
    claims = {"iss": iss, "token_use": "access", "sub": "x", "iat": "soon", "exp": 9999999999}
    token = await signed_with_pool_key(cloud, cloud_settings, pool_id, claims)
    out = await user_call(aws, "GetUser", {"AccessToken": token})
    message = refusal_of(out, 400, "NotAuthorizedException")
    assert message == "The token has no valid times."


def test_a_stored_private_key_that_is_not_rsa_cannot_sign_a_token() -> None:
    pem, public = ec_pair()
    key = PoolKey(box(SECRET).encrypt(pem), public, "key-1")
    with pytest.raises(ValueError, match="not an RSA key"):
        sign(SECRET, key, {"sub": "x"})


def test_a_stored_public_key_that_is_not_rsa_cannot_check_a_token() -> None:
    _, public = ec_pair()
    key = PoolKey(b"unused", public, "key-1")
    head = part_of({"alg": "RS256", "kid": "key-1", "typ": "JWT"})
    token = f"{head}.{part_of({'sub': 'x'})}.{b64(b'no-signature')}"
    with pytest.raises(ValueError, match="not an RSA key"):
        verify(key, token, datetime.now(UTC))


def test_a_stored_public_key_that_is_not_rsa_is_not_published_in_a_key_set() -> None:
    _, public = ec_pair()
    with pytest.raises(ValueError, match="not an RSA key"):
        jwk(PoolKey(b"unused", public, "key-1"))


def test_a_token_of_two_parts_is_refused_when_it_is_read() -> None:
    with pytest.raises(TokenRefused, match="not in the form this server gives out"):
        peek("one.two")
