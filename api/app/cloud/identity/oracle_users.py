"""The IAM user calls: create, get, list, update, delete, state and capabilities.

Deleting a user deletes its memberships, credentials and MFA devices with it (the foreign keys
cascade), and its API keys leave the keys table, so its signatures stop checking.
"""

from datetime import datetime
from typing import Any

from sqlalchemy import delete, select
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
    scoped,
    tenancy_of,
)
from app.cloud.identity.tables_oracle import OciCredential, OciMfaDevice
from app.cloud.identity.tables_oracle import OciUser as User
from app.models import CloudKey


async def find_user(call: Call, caller: Caller, user_ocid: str, lock: bool = False) -> User:
    """The user of this OCID in the key's tenancy and name prefix, or HIDDEN. `lock` holds its row
    until the commit, for a change."""
    statement = select(User).where(
        User.id == row_of("user", user_ocid), User.tenancy == tenancy_of(caller)
    )
    if lock:
        statement = statement.with_for_update()
    row = await call.session.scalar(statement)
    if row is None or not scoped(caller, row.name):
        raise HIDDEN
    return row


def user_json(row: User, mfa: bool = False) -> dict[str, Any]:
    return {
        "id": ocid("user", row.id),
        "compartmentId": row.tenancy,
        "name": row.name,
        "description": row.description,
        "email": row.email,
        "emailVerified": False,
        "dbUserName": row.db_user_name,
        "identityProviderId": None,
        "externalIdentifier": None,
        "timeCreated": _iso(row.created_at),
        "lifecycleState": "INACTIVE" if row.blocked else "ACTIVE",
        "inactiveStatus": None,
        "capabilities": row.capabilities or {},
        "isMfaActivated": mfa,
        **shape.tags_json(row.tags),
    }


def _iso(when: datetime | None) -> str | None:
    return when.isoformat() if when is not None else None


async def _mfa_users(call: Call, ids: list[int]) -> set[int]:
    """The users of `ids` that have an activated MFA device, in one query."""
    if not ids:
        return set()
    found = await call.session.scalars(
        select(OciMfaDevice.user_id).where(
            OciMfaDevice.user_id.in_(ids), OciMfaDevice.activated.is_(True)
        )
    )
    return set(found.all())


async def list_users(call: Call, caller: Caller) -> Any:
    query = query_of(call)
    compartment = query.get("compartmentId")
    if compartment is None:
        raise shape.missing("compartmentId")
    if compartment != tenancy_of(caller):
        raise shape.invalid("compartmentId must be the tenancy OCID, the root of IAM.")
    if caller.identity_prefix is None:
        return reply(call, [])
    statement = select(User).where(User.tenancy == tenancy_of(caller))
    statement = statement.where(User.name.startswith(caller.identity_prefix, autoescape=True))
    if "name" in query:
        statement = statement.where(User.name == query["name"])
    rows, next_page = await page_of(call, query, "users", statement, User.id)
    mfa = await _mfa_users(call, [row.id for row in rows])
    return reply(call, [user_json(row, row.id in mfa) for row in rows], next_page=next_page)


async def create_user(call: Call, caller: Caller) -> Any:
    body = await body_json(call)
    name = shape.name_of(body)
    if not scoped(caller, name):
        raise Refused(
            "NotAuthorized", "This key may not use a name outside its identity prefix.", 403
        )
    compartment = body.get("compartmentId")
    if compartment is None:
        raise shape.missing("compartmentId")
    if compartment != tenancy_of(caller):
        raise shape.invalid("compartmentId must be the tenancy OCID, the root of IAM.")
    row = User(
        tenancy=tenancy_of(caller),
        name=name,
        description=shape.text_of(body),
        email=shape.email_of(body),
        db_user_name=None,
        capabilities={},
        tags=shape.tags_of(body),
    )
    call.session.add(row)
    try:
        await saved(call.session, row)
    except IntegrityError:
        raise Refused("Conflict", "A user with that name already exists.", 409) from None
    return reply(call, user_json(row), 200)


async def get_user(call: Call, caller: Caller, user_ocid: str) -> Any:
    row = await find_user(call, caller, user_ocid)
    mfa = await _mfa_users(call, [row.id])
    return reply(call, user_json(row, row.id in mfa))


async def update_user(call: Call, caller: Caller, user_ocid: str) -> Any:
    row = await find_user(call, caller, user_ocid, lock=True)
    body = await body_json(call)
    if "description" in body:
        row.description = shape.text_of(body)
    if "email" in body:
        row.email = shape.email_of(body)
    if "dbUserName" in body:
        row.db_user_name = shape.name_of(body, "dbUserName")
    if "freeformTags" in body or "definedTags" in body:
        row.tags = shape.tags_of(body)
    await call.session.flush()
    mfa = await _mfa_users(call, [row.id])
    return reply(call, user_json(row, row.id in mfa))


async def delete_user(call: Call, caller: Caller, user_ocid: str) -> Any:
    row = await find_user(call, caller, user_ocid, lock=True)
    prefix = f"{tenancy_of(caller)}/{ocid('user', row.id)}/"
    await call.session.execute(
        delete(CloudKey).where(CloudKey.id.startswith(prefix, autoescape=True))
    )
    await call.session.execute(delete(OciCredential).where(OciCredential.user_id == row.id))
    await call.session.delete(row)
    await call.session.flush()
    return done(call)


async def update_state(call: Call, caller: Caller, user_ocid: str) -> Any:
    """Blocking a user makes its state INACTIVE; its keys then stop answering (see check_active)."""
    row = await find_user(call, caller, user_ocid, lock=True)
    body = await body_json(call)
    row.blocked = shape.bool_of(body, "blocked")
    await call.session.flush()
    return reply(call, user_json(row))


async def update_capabilities(call: Call, caller: Caller, user_ocid: str) -> Any:
    row = await find_user(call, caller, user_ocid, lock=True)
    body = await body_json(call)
    row.capabilities = {**(row.capabilities or {}), **shape.capabilities_of(body)}
    await call.session.flush()
    return reply(call, user_json(row))


async def check_active(call: Call, caller: Caller) -> None:
    """Refuses a signature made for a blocked user. Called once the key is known."""
    parts = caller.key_id.split("/")
    if len(parts) != 3 or not parts[1].startswith("ocid1.user.oc1.."):
        return
    try:
        user_row = row_of("user", parts[1])
    except Refused:
        return  # a key of another service, whose user is not one of ours
    row = await call.session.get(User, user_row)
    if row is not None and row.blocked:
        raise Refused(
            "NotAuthenticated", "The user is blocked, so its signatures are refused.", 401
        )
