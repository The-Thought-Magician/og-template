"""The key calls of a user: API signing keys, auth tokens and customer secret keys.

An uploaded API key is checked to be an RSA public key, and it is also a row of the keys table, so
that `auth.oracle_caller` finds it and checks the signatures made with it. A token or a secret is
random, shown once by the call that made it, and kept only as its SHA-256.
"""

import hashlib
import secrets
from datetime import UTC, datetime, timedelta
from typing import Any

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from app.cloud.auth import Caller
from app.cloud.call import Call, Refused
from app.cloud.identity import oracle_shape as shape
from app.cloud.identity.oracle_common import (
    HIDDEN,
    body_json,
    done,
    ocid,
    page_of,
    query_of,
    reply,
    row_of,
    saved,
    tenancy_of,
)
from app.cloud.identity.oracle_users import find_user
from app.cloud.identity.settings_oracle import IdentityOracleSettings
from app.cloud.identity.tables_oracle import OciCredential as Credential
from app.models import CloudKey

KEY_BITS_MIN = 2048  # not confirmed: the cloud's own limits for an uploaded key
KEY_BITS_MAX = 4096
API_KEY = "api_key"
AUTH_TOKEN = "auth_token"
SECRET_KEY = "customer_secret_key"


def digest(secret: str) -> str:
    return hashlib.sha256(secret.encode()).hexdigest()


def new_secret(size: int = 30) -> str:
    return secrets.token_urlsafe(size)


def credential_json(kind: str, row: Credential) -> dict[str, Any]:
    """The credential as the cloud's answers show it. A secret is never in this answer."""
    names = {API_KEY: "apiKey", AUTH_TOKEN: "authToken", SECRET_KEY: "customerSecretKey"}
    base = {
        "id": ocid(names.get(kind, kind), row.id),
        "userId": ocid("user", row.user_id),
        "description": row.description,
        "timeCreated": _iso(row.created_at),
        "timeExpires": _iso(row.expires_at),
        "lifecycleState": "INACTIVE" if row.inactive else "ACTIVE",
        "inactiveStatus": None,
    }
    if kind == API_KEY:
        return {
            "keyId": f"{row.tenancy}/{ocid('user', row.user_id)}/{row.fingerprint}",
            "keyValue": row.public_pem,
            "fingerprint": row.fingerprint,
            "userId": ocid("user", row.user_id),
            "timeCreated": _iso(row.created_at),
            "lifecycleState": base["lifecycleState"],
            "inactiveStatus": None,
        }
    if kind == SECRET_KEY:
        return {
            "id": base["id"],
            "userId": base["userId"],
            "displayName": row.display_name,
            "timeCreated": base["timeCreated"],
            "lifecycleState": base["lifecycleState"],
        }
    return base


def _iso(when: datetime | None) -> str | None:
    return when.isoformat() if when is not None else None


def public_key_of(pem: str) -> rsa.RSAPublicKey:
    """The RSA public key of a PEM text, and its size checked; any other text is refused."""
    try:
        key = serialization.load_pem_public_key(pem.encode())
    except (ValueError, TypeError):
        raise shape.invalid("The key is not a PEM public key.") from None
    if not isinstance(key, rsa.RSAPublicKey) or not KEY_BITS_MIN <= key.key_size <= KEY_BITS_MAX:
        raise shape.invalid("The key must be an RSA public key of 2048 to 4096 bits.")
    return key


def fingerprint_of(key: rsa.RSAPublicKey) -> str:
    """The colon-separated MD5 of the DER public key, as the cloud's signer shows it."""
    der = key.public_bytes(
        serialization.Encoding.DER, serialization.PublicFormat.SubjectPublicKeyInfo
    )
    digest_bytes = hashlib.md5(der, usedforsecurity=False).digest()
    return ":".join(f"{byte:02x}" for byte in digest_bytes)


async def find_credential(
    call: Call,
    caller: Caller,
    user_id: int,
    kind: str,
    *,
    ocid_kind: str = "",
    ocid_text: str | None = None,
    fingerprint: str | None = None,
) -> Credential:
    """One credential of the user, found by its OCID (of `ocid_kind`) or its fingerprint, or
    HIDDEN. Another user's credential is not found, as the cloud does it."""
    statement = select(Credential).where(
        Credential.user_id == user_id,
        Credential.kind == kind,
        Credential.tenancy == tenancy_of(caller),
    )
    if fingerprint is not None:
        statement = statement.where(Credential.fingerprint == fingerprint)
    else:
        statement = statement.where(Credential.id == row_of(ocid_kind, ocid_text or ""))
    row = await call.session.scalar(statement)
    if row is None:
        raise HIDDEN
    return row


async def _owned_user(call: Call, caller: Caller, user_ocid: str, lock: bool = False) -> Any:
    return await find_user(call, caller, user_ocid, lock=lock)


async def credential_page(
    call: Call, user_id: int, kind: str
) -> tuple[list[Credential], str | None]:
    """One page of the user's credentials of `kind`. The page token is bound to this user and kind,
    so a token from another list is refused."""
    statement = select(Credential).where(Credential.user_id == user_id, Credential.kind == kind)
    return await page_of(
        call, query_of(call), f"credentials/{user_id}/{kind}", statement, Credential.id
    )


async def upload_api_key(call: Call, caller: Caller, user_ocid: str) -> Any:
    user = await _owned_user(call, caller, user_ocid, lock=True)
    body = await body_json(call)
    pem = body.get("key")
    if not isinstance(pem, str):
        raise shape.missing("key")
    key = public_key_of(pem)
    fingerprint = fingerprint_of(key)
    tenancy = tenancy_of(caller)
    key_id = f"{tenancy}/{ocid('user', user.id)}/{fingerprint}"
    if await call.session.get(CloudKey, key_id) is not None:
        raise Refused("Conflict", "That API key is already uploaded.", 409)
    row = Credential(
        tenancy=tenancy,
        user_id=user.id,
        kind=API_KEY,
        fingerprint=fingerprint,
        public_pem=pem,
    )
    call.session.add(row)
    # The signature check reads the keys table, and a key inherits the identity prefix of the key
    # that uploaded it, so the user's calls see the same names as that key does.
    call.session.add(
        CloudKey(
            id=key_id,
            cloud="oracle",
            public_key=pem,
            identity_prefix=caller.identity_prefix,
        )
    )
    try:
        await saved(call.session, row)
    except IntegrityError:
        raise Refused("Conflict", "That API key is already uploaded.", 409) from None
    return reply(call, credential_json(API_KEY, row))


async def list_api_keys(call: Call, caller: Caller, user_ocid: str) -> Any:
    user = await _owned_user(call, caller, user_ocid)
    rows, next_page = await credential_page(call, user.id, API_KEY)
    return reply(call, [credential_json(API_KEY, row) for row in rows], next_page=next_page)


async def delete_api_key(call: Call, caller: Caller, user_ocid: str, fingerprint: str) -> Any:
    user = await _owned_user(call, caller, user_ocid, lock=True)
    row = await find_credential(call, caller, user.id, API_KEY, fingerprint=fingerprint)
    key_id = f"{tenancy_of(caller)}/{ocid('user', user.id)}/{fingerprint}"
    key = await call.session.get(CloudKey, key_id)
    if key is not None:
        await call.session.delete(key)
    await call.session.delete(row)
    await call.session.flush()
    return done(call)


async def create_auth_token(
    call: Call, caller: Caller, user_ocid: str, settings: IdentityOracleSettings
) -> Any:
    user = await _owned_user(call, caller, user_ocid, lock=True)
    body = await body_json(call)
    token = new_secret()
    row = Credential(
        tenancy=tenancy_of(caller),
        user_id=user.id,
        kind=AUTH_TOKEN,
        description=shape.text_of(body),
        secret_hash=digest(token),
        expires_at=datetime.now(UTC) + timedelta(days=settings.auth_token_days),
    )
    call.session.add(row)
    await saved(call.session, row)
    answer = credential_json(AUTH_TOKEN, row)
    answer["token"] = token
    return reply(call, answer)


async def list_auth_tokens(call: Call, caller: Caller, user_ocid: str) -> Any:
    user = await _owned_user(call, caller, user_ocid)
    rows, next_page = await credential_page(call, user.id, AUTH_TOKEN)
    return reply(call, [credential_json(AUTH_TOKEN, row) for row in rows], next_page=next_page)


async def update_auth_token(call: Call, caller: Caller, user_ocid: str, token_ocid: str) -> Any:
    user = await _owned_user(call, caller, user_ocid, lock=True)
    row = await find_credential(
        call, caller, user.id, AUTH_TOKEN, ocid_kind="authToken", ocid_text=token_ocid
    )
    body = await body_json(call)
    row.description = shape.text_of(body)
    await call.session.flush()
    return reply(call, credential_json(AUTH_TOKEN, row))


async def delete_auth_token(call: Call, caller: Caller, user_ocid: str, token_ocid: str) -> Any:
    user = await _owned_user(call, caller, user_ocid, lock=True)
    row = await find_credential(
        call, caller, user.id, AUTH_TOKEN, ocid_kind="authToken", ocid_text=token_ocid
    )
    await call.session.delete(row)
    await call.session.flush()
    return done(call)


async def create_customer_secret_key(call: Call, caller: Caller, user_ocid: str) -> Any:
    user = await _owned_user(call, caller, user_ocid, lock=True)
    body = await body_json(call)
    secret = new_secret()
    row = Credential(
        tenancy=tenancy_of(caller),
        user_id=user.id,
        kind=SECRET_KEY,
        display_name=shape.name_of(body, "displayName"),
        secret_hash=digest(secret),
    )
    call.session.add(row)
    await saved(call.session, row)
    answer = credential_json(SECRET_KEY, row)
    answer["key"] = secret
    return reply(call, answer)


async def list_customer_secret_keys(call: Call, caller: Caller, user_ocid: str) -> Any:
    user = await _owned_user(call, caller, user_ocid)
    rows, next_page = await credential_page(call, user.id, SECRET_KEY)
    return reply(call, [credential_json(SECRET_KEY, row) for row in rows], next_page=next_page)


async def update_customer_secret_key(
    call: Call, caller: Caller, user_ocid: str, key_ocid: str
) -> Any:
    user = await _owned_user(call, caller, user_ocid, lock=True)
    row = await find_credential(
        call, caller, user.id, SECRET_KEY, ocid_kind="customerSecretKey", ocid_text=key_ocid
    )
    body = await body_json(call)
    row.display_name = shape.name_of(body, "displayName")
    await call.session.flush()
    return reply(call, credential_json(SECRET_KEY, row))


async def delete_customer_secret_key(
    call: Call, caller: Caller, user_ocid: str, key_ocid: str
) -> Any:
    user = await _owned_user(call, caller, user_ocid, lock=True)
    row = await find_credential(
        call, caller, user.id, SECRET_KEY, ocid_kind="customerSecretKey", ocid_text=key_ocid
    )
    await call.session.delete(row)
    await call.session.flush()
    return done(call)
