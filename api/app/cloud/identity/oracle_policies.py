"""The IAM policy calls. A policy's statements are checked and kept as written; they are never run
here, because this server does not enforce policies on other calls (see the docs).

Only the tenancy is a compartment here: this server does not build compartments, so a policy in
another compartment is refused with a plain sentence.
"""

from datetime import datetime
from typing import Any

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
    scoped,
    tenancy_of,
)
from app.cloud.identity.settings_oracle import IdentityOracleSettings
from app.cloud.identity.tables_oracle import OciPolicy as Policy

NO_COMPARTMENTS = Refused(
    "InvalidParameter",
    "Compartments are not built on this server; a policy must be in the tenancy.",
    400,
)


def policy_json(row: Policy) -> dict[str, Any]:
    return {
        "id": ocid("policy", row.id),
        "compartmentId": row.compartment,
        "name": row.name,
        "description": row.description,
        "statements": list(row.statements or []),
        "versionDate": row.version_date.isoformat() if row.version_date else None,
        "timeCreated": _iso(row.created_at),
        "lifecycleState": "ACTIVE",
        "inactiveStatus": None,
        **shape.tags_json(row.tags),
    }


def _iso(when: datetime | None) -> str | None:
    return when.isoformat() if when is not None else None


def _compartment(body: dict[str, Any], caller: Caller) -> str:
    compartment = body.get("compartmentId")
    if compartment is None:
        raise shape.missing("compartmentId")
    if compartment != tenancy_of(caller):
        raise NO_COMPARTMENTS
    return compartment


async def find_policy(call: Call, caller: Caller, policy_ocid: str, lock: bool = False) -> Policy:
    statement = select(Policy).where(
        Policy.id == row_of("policy", policy_ocid), Policy.tenancy == tenancy_of(caller)
    )
    if lock:
        statement = statement.with_for_update()
    row = await call.session.scalar(statement)
    if row is None or not scoped(caller, row.name):
        raise HIDDEN
    return row


async def list_policies(call: Call, caller: Caller) -> Any:
    query = query_of(call)
    compartment = query.get("compartmentId")
    if compartment is None:
        raise shape.missing("compartmentId")
    if compartment != tenancy_of(caller):
        raise NO_COMPARTMENTS
    if caller.identity_prefix is None:
        return reply(call, [])
    statement = select(Policy).where(Policy.tenancy == tenancy_of(caller))
    statement = statement.where(Policy.name.startswith(caller.identity_prefix, autoescape=True))
    if "name" in query:
        statement = statement.where(Policy.name == query["name"])
    rows, next_page = await page_of(call, query, "policies", statement, Policy.id)
    return reply(call, [policy_json(row) for row in rows], next_page=next_page)


async def create_policy(call: Call, caller: Caller, settings: IdentityOracleSettings) -> Any:
    body = await body_json(call)
    name = shape.name_of(body)
    if not scoped(caller, name):
        raise Refused(
            "NotAuthorized", "This key may not use a name outside its identity prefix.", 403
        )
    compartment = _compartment(body, caller)
    row = Policy(
        tenancy=tenancy_of(caller),
        compartment=compartment,
        name=name,
        description=shape.text_of(body),
        statements=shape.statements_of(body, settings),
        version_date=shape.when_of(body, "versionDate"),
        tags=shape.tags_of(body),
    )
    call.session.add(row)
    try:
        await saved(call.session, row)
    except IntegrityError:
        raise Refused("Conflict", "A policy with that name already exists.", 409) from None
    return reply(call, policy_json(row))


async def get_policy(call: Call, caller: Caller, policy_ocid: str) -> Any:
    return reply(call, policy_json(await find_policy(call, caller, policy_ocid)))


async def update_policy(
    call: Call, caller: Caller, policy_ocid: str, settings: IdentityOracleSettings
) -> Any:
    row = await find_policy(call, caller, policy_ocid, lock=True)
    body = await body_json(call)
    if "description" in body:
        row.description = shape.text_of(body)
    if "statements" in body:
        row.statements = shape.statements_of(body, settings)
    if "versionDate" in body:
        row.version_date = shape.when_of(body, "versionDate")
    if "freeformTags" in body or "definedTags" in body:
        row.tags = shape.tags_of(body)
    await call.session.flush()
    return reply(call, policy_json(row))


async def delete_policy(call: Call, caller: Caller, policy_ocid: str) -> Any:
    row = await find_policy(call, caller, policy_ocid, lock=True)
    await call.session.delete(row)
    await call.session.flush()
    return done(call)
