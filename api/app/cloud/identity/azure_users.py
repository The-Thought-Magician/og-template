"""Microsoft Graph users (`/v1.0/users`): create, read, list, change, delete, memberOf and delta.

A password is kept only as the app's password hash (app/auth/passwords.py), and it is never sent
back.
Signing in with the password is not built here; see docs/cloud/identity-azure.md.
"""

import asyncio
from typing import Any

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from starlette.responses import Response

from app.auth import passwords
from app.cloud.call import Call, Refused
from app.cloud.identity import azure_checks, azure_deleted, azure_delta, azure_members
from app.cloud.identity import azure_odata as odata
from app.cloud.identity.azure_lists import (
    BAD,
    body,
    count_rows,
    fetch,
    flag,
    list_rows,
    no_content,
    one,
    only,
    request_id,
    text,
)
from app.cloud.identity.azure_objects import USERS, user_json
from app.cloud.identity.tables_azure import EntraUser, new_id

CREATE = frozenset(
    {
        "accountEnabled",
        "displayName",
        "mailNickname",
        "userPrincipalName",
        "passwordProfile",
        "passwordPolicies",
    }
)
UPDATE = CREATE
NEEDED = ("accountEnabled", "displayName", "mailNickname", "userPrincipalName", "passwordProfile")
PROFILE = frozenset({"password", "forceChangePasswordNextSignIn"})
DUPLICATE = "Another object with the same value for userPrincipalName already exists."
NOT_BUILT = "NotImplemented"


def _upn(data: dict[str, Any]) -> str:
    value = text(data, "userPrincipalName", 113, required=True) or ""
    name, sep, domain = value.partition("@")
    if not sep or not name or not domain or " " in value:
        raise Refused(BAD, "userPrincipalName must be an address such as name@example.com.", 400)
    # Graph does not tell names apart by case, and sign-in lowers what a person types, so we keep it
    # lower.
    return value.lower()


def _password(profile: Any) -> tuple[str, bool]:
    if not isinstance(profile, dict):
        raise Refused(BAD, "passwordProfile must be an object.", 400)
    only(profile, PROFILE)
    secret = text(profile, "password", 256, required=True) or ""
    return passwords.hash(secret), flag(profile, "forceChangePasswordNextSignIn") or False


async def _taken(call: Call, upn: str, except_id: str | None = None) -> None:
    found = (
        await call.session.execute(select(EntraUser.id).where(EntraUser.user_principal_name == upn))
    ).scalar_one_or_none()
    if found is not None and found != except_id:
        raise Refused(BAD, DUPLICATE, 400)


async def create(call: Call) -> Response:
    data = body(call)
    only(data, CREATE)
    for name in NEEDED:
        if name not in data:
            raise Refused(BAD, f"Send {name}; a user needs it.", 400)
    upn = _upn(data)
    await _taken(call, upn)
    password_hash, force = await asyncio.to_thread(_password, data["passwordProfile"])
    enabled = flag(data, "accountEnabled")
    if enabled is None:
        raise Refused(BAD, "accountEnabled must be true or false.", 400)
    row = EntraUser(
        id=new_id(),
        user_principal_name=upn,
        display_name=text(data, "displayName", 256, required=True) or "",
        mail_nickname=text(data, "mailNickname", 64, required=True) or "",
        account_enabled=enabled,
        password_hash=password_hash,
        force_change=force,
        password_policies=text(data, "passwordPolicies", 64),
        created_at=call.now,
    )
    call.session.add(row)
    try:
        await call.session.flush()
    except IntegrityError:
        raise Refused(BAD, DUPLICATE, 400) from None
    await azure_delta.log_change(call, "users", row.id)
    return odata.json_response(201, user_json(row), request_id(call))


async def update(call: Call, user_id: str) -> Response:
    data = body(call)
    only(data, UPDATE)
    row = await fetch(call, EntraUser, user_id, "user")
    if (name := text(data, "displayName", 256)) is not None:
        row.display_name = name
    if (nick := text(data, "mailNickname", 64)) is not None:
        row.mail_nickname = nick
    if (upn := text(data, "userPrincipalName", 113)) is not None:
        upn = _upn({"userPrincipalName": upn})
        await _taken(call, upn, except_id=row.id)
        row.user_principal_name = upn
    if (enabled := flag(data, "accountEnabled")) is not None:
        row.account_enabled = enabled
    if "passwordProfile" in data:
        row.password_hash, row.force_change = await asyncio.to_thread(
            _password, data["passwordProfile"]
        )
    if "passwordPolicies" in data:
        row.password_policies = text(data, "passwordPolicies", 64)
    await azure_delta.log_change(call, "users", row.id)
    return no_content(call)


async def delete(call: Call, user_id: str) -> Response:
    """Deletes the user into the deleted items. The row goes before its memberships are forgotten,
    so a
    membership that is being added at the same time waits for this delete (see
    azure_lists.fetch)."""
    row = await fetch(call, EntraUser, user_id, "user")
    await azure_deleted.keep(call, "users", row)
    await call.session.delete(row)
    await call.session.flush()
    await azure_members.forget(call, row.id)
    await azure_delta.log_change(call, "users", row.id, removed=True)
    return no_content(call)


async def run(call: Call, parts: list[str]) -> Response:
    """Answers the calls under /users. `parts` is the path after it, already unquoted."""
    match (call.request.method, parts):
        case ("GET", []):
            return await list_rows(call, USERS)
        case ("GET", ["$count"]):
            return await count_rows(call, USERS)
        case ("GET", ["delta"] | ["delta()"]):
            return await azure_delta.delta(call, USERS)
        case ("POST", []):
            return await create(call)
        case ("GET", [user_id]):
            return await one(call, USERS, await fetch(call, EntraUser, user_id, "user"))
        case ("PATCH", [user_id]):
            return await update(call, user_id)
        case ("DELETE", [user_id]):
            return await delete(call, user_id)
        case ("GET", [user_id, "memberOf"]):
            return await azure_members.member_of(call, user_id, "user", transitive=False)
        case ("GET", [user_id, "transitiveMemberOf"]):
            return await azure_members.member_of(call, user_id, "user", transitive=True)
        case ("POST", [user_id, action]) if action in azure_checks.ACTIONS:
            return await azure_checks.answer(call, user_id, "user", action)
    raise Refused(NOT_BUILT, "This users call is not built on this server.", 501)
