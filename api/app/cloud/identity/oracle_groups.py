"""The IAM group calls, and the memberships that put a user in a group.

A membership is one row per user and group; adding one twice is refused with a conflict.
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
from app.cloud.identity.oracle_users import find_user
from app.cloud.identity.tables_oracle import (
    OciGroup as Group,
)
from app.cloud.identity.tables_oracle import (
    OciMembership as Membership,
)
from app.cloud.identity.tables_oracle import (
    OciUser as User,
)


def group_json(row: Group) -> dict[str, Any]:
    return {
        "id": ocid("group", row.id),
        "compartmentId": row.tenancy,
        "name": row.name,
        "description": row.description,
        "timeCreated": _iso(row.created_at),
        "lifecycleState": "ACTIVE",
        "inactiveStatus": None,
        **shape.tags_json(row.tags),
    }


def membership_json(row: Membership) -> dict[str, Any]:
    return {
        "id": ocid("usergroupmembership", row.id),
        "compartmentId": row.tenancy,
        "userId": ocid("user", row.user_id),
        "groupId": ocid("group", row.group_id),
        "timeCreated": _iso(row.created_at),
        "lifecycleState": "ACTIVE",
        "inactiveStatus": None,
    }


def _iso(when: datetime | None) -> str | None:
    return when.isoformat() if when is not None else None


async def find_group(call: Call, caller: Caller, group_ocid: str, lock: bool = False) -> Group:
    statement = select(Group).where(
        Group.id == row_of("group", group_ocid), Group.tenancy == tenancy_of(caller)
    )
    if lock:
        statement = statement.with_for_update()
    row = await call.session.scalar(statement)
    if row is None or not scoped(caller, row.name):
        raise HIDDEN
    return row


async def _find_membership(call: Call, caller: Caller, membership_ocid: str) -> Membership:
    """A membership whose user and group are in the key's tenancy and prefix, or HIDDEN."""
    row = await call.session.get(Membership, row_of("usergroupmembership", membership_ocid))
    if row is None or row.tenancy != tenancy_of(caller):
        raise HIDDEN
    user = await call.session.get(User, row.user_id)
    if user is None or not scoped(caller, user.name):
        raise HIDDEN
    # The group needs the same check: a key may not see or change a group outside its prefix.
    group = await call.session.get(Group, row.group_id)
    if group is None or not scoped(caller, group.name):
        raise HIDDEN
    return row


async def list_groups(call: Call, caller: Caller) -> Any:
    query = query_of(call)
    compartment = query.get("compartmentId")
    if compartment is None:
        raise shape.missing("compartmentId")
    if compartment != tenancy_of(caller):
        raise shape.invalid("compartmentId must be the tenancy OCID, the root of IAM.")
    if caller.identity_prefix is None:
        return reply(call, [])
    statement = select(Group).where(Group.tenancy == tenancy_of(caller))
    statement = statement.where(Group.name.startswith(caller.identity_prefix, autoescape=True))
    if "name" in query:
        statement = statement.where(Group.name == query["name"])
    rows, next_page = await page_of(call, query, "groups", statement, Group.id)
    return reply(call, [group_json(row) for row in rows], next_page=next_page)


async def create_group(call: Call, caller: Caller) -> Any:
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
    row = Group(
        tenancy=tenancy_of(caller),
        name=name,
        description=shape.text_of(body),
        tags=shape.tags_of(body),
    )
    call.session.add(row)
    try:
        await saved(call.session, row)
    except IntegrityError:
        raise Refused("Conflict", "A group with that name already exists.", 409) from None
    return reply(call, group_json(row))


async def get_group(call: Call, caller: Caller, group_ocid: str) -> Any:
    return reply(call, group_json(await find_group(call, caller, group_ocid)))


async def update_group(call: Call, caller: Caller, group_ocid: str) -> Any:
    row = await find_group(call, caller, group_ocid, lock=True)
    body = await body_json(call)
    if "description" in body:
        row.description = shape.text_of(body)
    if "freeformTags" in body or "definedTags" in body:
        row.tags = shape.tags_of(body)
    await call.session.flush()
    return reply(call, group_json(row))


async def delete_group(call: Call, caller: Caller, group_ocid: str) -> Any:
    row = await find_group(call, caller, group_ocid, lock=True)
    await call.session.execute(delete(Membership).where(Membership.group_id == row.id))
    await call.session.delete(row)
    await call.session.flush()
    return done(call)


async def add_membership(call: Call, caller: Caller) -> Any:
    body = await body_json(call)
    if "userId" not in body:
        raise shape.missing("userId")
    if "groupId" not in body:
        raise shape.missing("groupId")
    user = await find_user(call, caller, str(body["userId"]))
    group = await find_group(call, caller, str(body["groupId"]), lock=True)
    existing = await call.session.scalar(
        select(Membership).where(Membership.user_id == user.id, Membership.group_id == group.id)
    )
    if existing is not None:
        raise Refused("Conflict", "The user is already in that group.", 409)
    row = Membership(tenancy=tenancy_of(caller), user_id=user.id, group_id=group.id)
    call.session.add(row)
    try:
        await saved(call.session, row)
    except IntegrityError:
        raise Refused("Conflict", "The user is already in that group.", 409) from None
    return reply(call, membership_json(row))


async def list_memberships(call: Call, caller: Caller) -> Any:
    query = query_of(call)
    compartment = query.get("compartmentId")
    if compartment is None:
        raise shape.missing("compartmentId")
    if compartment != tenancy_of(caller):
        raise shape.invalid("compartmentId must be the tenancy OCID, the root of IAM.")
    if caller.identity_prefix is None:
        return reply(call, [])
    statement = select(Membership).where(Membership.tenancy == tenancy_of(caller))
    statement = statement.join(User, User.id == Membership.user_id)
    statement = statement.where(User.name.startswith(caller.identity_prefix, autoescape=True))
    statement = statement.join(Group, Group.id == Membership.group_id)
    statement = statement.where(Group.name.startswith(caller.identity_prefix, autoescape=True))
    if "userId" in query:
        statement = statement.where(Membership.user_id == row_of("user", query["userId"]))
    if "groupId" in query:
        statement = statement.where(Membership.group_id == row_of("group", query["groupId"]))
    rows, next_page = await page_of(call, query, "memberships", statement, Membership.id)
    return reply(call, [membership_json(row) for row in rows], next_page=next_page)


async def get_membership(call: Call, caller: Caller, membership_ocid: str) -> Any:
    return reply(call, membership_json(await _find_membership(call, caller, membership_ocid)))


async def remove_membership(call: Call, caller: Caller, membership_ocid: str) -> Any:
    row = await _find_membership(call, caller, membership_ocid)
    await call.session.delete(row)
    await call.session.flush()
    return done(call)
