"""The password calls of a user: the console password, SMTP, database, Swift and OAuth client
credentials.

A password the cloud makes (console, SMTP, Swift, OAuth) is random and shown once by the call that
made it. The console password and a database password are kept with the app's hasher; the others
are kept as their SHA-256, since they are random. A database password is the one the caller sends,
so it is hashed and never sent back.
"""

import asyncio
from datetime import UTC, datetime
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from app.auth import passwords
from app.cloud.auth import Caller
from app.cloud.call import Call, Refused
from app.cloud.identity import oracle_shape as shape
from app.cloud.identity.oracle_common import body_json, done, ocid, reply, saved, tenancy_of
from app.cloud.identity.oracle_keys import (
    credential_page,
    digest,
    find_credential,
    new_secret,
)
from app.cloud.identity.oracle_users import find_user
from app.cloud.identity.tables_oracle import OciCredential as Credential
from app.cloud.identity.tables_oracle import OciUser as User

SMTP = "smtp"
DB = "db"
SWIFT = "swift"
OAUTH = "oauth"
OCID_KIND = {
    SMTP: "smtpCredential",
    DB: "dbCredential",
    SWIFT: "swiftPassword",
    OAUTH: "oauth2ClientCredential",
}
NO_PASSWORD = Refused("NotAuthorizedOrNotFound", "The user has no console password.", 404)


def _iso(when: datetime | None) -> str | None:
    return when.isoformat() if when is not None else None


async def _hash(password: str) -> str:
    """The app's hasher, run in a thread since it is slow by design."""
    return await asyncio.to_thread(passwords.hash, password)


def _secret_json(
    kind: str, row: Credential, user: User, secret: str | None = None
) -> dict[str, Any]:
    answer: dict[str, Any] = {
        "id": ocid(OCID_KIND[kind], row.id),
        "userId": ocid("user", row.user_id),
        "description": row.description,
        "timeCreated": _iso(row.created_at),
        "lifecycleState": "INACTIVE" if row.inactive else "ACTIVE",
        "inactiveStatus": None,
    }
    if kind in (SMTP, SWIFT):
        # The name the cloud uses for these is not confirmed; this server shows the user's name.
        answer["username"] = user.name
    if kind == OAUTH:
        answer["name"] = row.display_name
    if secret is not None:
        answer["password"] = secret
    return answer


async def _add(
    session: AsyncSession, caller: Caller, user: User, kind: str, **fields: Any
) -> Credential:
    row = Credential(tenancy=tenancy_of(caller), user_id=user.id, kind=kind, **fields)
    session.add(row)
    return await saved(session, row)


async def _user_for(call: Call, caller: Caller, user_ocid: str, lock: bool = False) -> User:
    return await find_user(call, caller, user_ocid, lock=lock)


async def create_or_reset_ui_password(call: Call, caller: Caller, user_ocid: str) -> Any:
    """A new console password, shown once. It replaces the old one, which stops working."""
    user = await _user_for(call, caller, user_ocid, lock=True)
    password = new_secret(16)
    user.ui_password_hash = await _hash(password)
    user.ui_password_at = datetime.now(UTC)
    await call.session.flush()
    return reply(
        call,
        {
            "userId": ocid("user", user.id),
            "password": password,
            "timeCreated": _iso(user.ui_password_at),
            "lifecycleState": "ACTIVE",
        },
    )


async def get_ui_password_information(call: Call, caller: Caller, user_ocid: str) -> Any:
    user = await _user_for(call, caller, user_ocid)
    if user.ui_password_hash is None:
        raise NO_PASSWORD
    return reply(
        call,
        {
            "userId": ocid("user", user.id),
            "timeCreated": _iso(user.ui_password_at),
            "lifecycleState": "ACTIVE",
        },
    )


async def create_smtp(call: Call, caller: Caller, user_ocid: str) -> Any:
    user = await _user_for(call, caller, user_ocid, lock=True)
    body = await body_json(call)
    secret = new_secret()
    row = await _add(
        call.session,
        caller,
        user,
        SMTP,
        description=shape.text_of(body),
        secret_hash=digest(secret),
    )
    return reply(call, _secret_json(SMTP, row, user, secret))


async def list_smtp(call: Call, caller: Caller, user_ocid: str) -> Any:
    return await _list(call, caller, user_ocid, SMTP)


async def update_smtp(call: Call, caller: Caller, user_ocid: str, row_ocid: str) -> Any:
    return await _update_description(call, caller, user_ocid, row_ocid, SMTP)


async def delete_smtp(call: Call, caller: Caller, user_ocid: str, row_ocid: str) -> Any:
    return await _delete(call, caller, user_ocid, row_ocid, SMTP)


async def create_db(call: Call, caller: Caller, user_ocid: str) -> Any:
    """The caller sends the password. It is hashed with the app's hasher and not sent back."""
    user = await _user_for(call, caller, user_ocid, lock=True)
    body = await body_json(call)
    password = body.get("password")
    if not isinstance(password, str) or not 1 <= len(password) <= 256:
        raise shape.invalid("password must be text of 1 to 256 characters.")
    row = await _add(
        call.session,
        caller,
        user,
        DB,
        description=shape.text_of(body),
        secret_hash=await _hash(password),
    )
    return reply(call, _secret_json(DB, row, user))


async def list_db(call: Call, caller: Caller, user_ocid: str) -> Any:
    return await _list(call, caller, user_ocid, DB)


async def delete_db(call: Call, caller: Caller, user_ocid: str, row_ocid: str) -> Any:
    return await _delete(call, caller, user_ocid, row_ocid, DB)


async def create_swift(call: Call, caller: Caller, user_ocid: str) -> Any:
    user = await _user_for(call, caller, user_ocid, lock=True)
    body = await body_json(call)
    secret = new_secret()
    row = await _add(
        call.session,
        caller,
        user,
        SWIFT,
        description=shape.text_of(body),
        secret_hash=digest(secret),
    )
    return reply(call, _secret_json(SWIFT, row, user, secret))


async def list_swift(call: Call, caller: Caller, user_ocid: str) -> Any:
    return await _list(call, caller, user_ocid, SWIFT)


async def update_swift(call: Call, caller: Caller, user_ocid: str, row_ocid: str) -> Any:
    return await _update_description(call, caller, user_ocid, row_ocid, SWIFT)


async def delete_swift(call: Call, caller: Caller, user_ocid: str, row_ocid: str) -> Any:
    return await _delete(call, caller, user_ocid, row_ocid, SWIFT)


async def create_oauth(call: Call, caller: Caller, user_ocid: str) -> Any:
    user = await _user_for(call, caller, user_ocid, lock=True)
    body = await body_json(call)
    secret = new_secret()
    row = await _add(
        call.session,
        caller,
        user,
        OAUTH,
        description=shape.text_of(body),
        display_name=shape.name_of(body),
        secret_hash=digest(secret),
    )
    return reply(call, _secret_json(OAUTH, row, user, secret))


async def list_oauth(call: Call, caller: Caller, user_ocid: str) -> Any:
    return await _list(call, caller, user_ocid, OAUTH)


async def update_oauth(call: Call, caller: Caller, user_ocid: str, row_ocid: str) -> Any:
    """`isResetPassword` true makes a new secret, shown once, and the old one stops working."""
    user = await _user_for(call, caller, user_ocid, lock=True)
    row = await find_credential(
        call, caller, user.id, OAUTH, ocid_kind=OCID_KIND[OAUTH], ocid_text=row_ocid
    )
    body = await body_json(call)
    row.description = shape.text_of(body)
    secret = None
    if body.get("isResetPassword") is True:
        secret = new_secret()
        row.secret_hash = digest(secret)
    elif "isResetPassword" in body and not isinstance(body["isResetPassword"], bool):
        raise shape.invalid("isResetPassword must be true or false.")
    await call.session.flush()
    return reply(call, _secret_json(OAUTH, row, user, secret))


async def delete_oauth(call: Call, caller: Caller, user_ocid: str, row_ocid: str) -> Any:
    return await _delete(call, caller, user_ocid, row_ocid, OAUTH)


async def _list(call: Call, caller: Caller, user_ocid: str, kind: str) -> Any:
    user = await _user_for(call, caller, user_ocid)
    rows, next_page = await credential_page(call, user.id, kind)
    return reply(call, [_secret_json(kind, row, user) for row in rows], next_page=next_page)


async def _update_description(
    call: Call, caller: Caller, user_ocid: str, row_ocid: str, kind: str
) -> Any:
    user = await _user_for(call, caller, user_ocid, lock=True)
    row = await find_credential(
        call, caller, user.id, kind, ocid_kind=OCID_KIND[kind], ocid_text=row_ocid
    )
    body = await body_json(call)
    row.description = shape.text_of(body)
    await call.session.flush()
    return reply(call, _secret_json(kind, row, user))


async def _delete(call: Call, caller: Caller, user_ocid: str, row_ocid: str, kind: str) -> Any:
    user = await _user_for(call, caller, user_ocid, lock=True)
    row = await find_credential(
        call, caller, user.id, kind, ocid_kind=OCID_KIND[kind], ocid_text=row_ocid
    )
    await call.session.delete(row)
    await call.session.flush()
    return done(call)
