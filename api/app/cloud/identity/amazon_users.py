"""Cognito users as an admin and a sign-up see them: sign-up and its code, admin creation, reading,
attributes, enabling, passwords, listing, and the membership of groups.

The calls that need a user's own access token (GetUser, UpdateUserAttributes and the rest) are in
amazon_self.py. A wrong client secret, and a name that does not exist under a client that hides
existing names, are answered in the same way, as the client's setting says.
"""

import secrets
from typing import Any

from sqlalchemy import delete, select

from app.auth import passwords
from app.cloud.call import Refused
from app.cloud.identity import amazon_codes as codes
from app.cloud.identity import amazon_refused as refused_by
from app.cloud.identity.amazon_clients import client_and_pool, secret_hash_ok
from app.cloud.identity.amazon_common import (
    MAX_PAGE,
    Ask,
    Params,
    add_new,
    as_list,
    attributes,
    check_password,
    epoch,
    flag,
    invalid,
    new_sub,
    optional,
    page_in,
    page_out,
    required,
    strings,
    user_of,
    valid_username,
    whole,
)
from app.cloud.identity.amazon_groups import group_out
from app.cloud.identity.amazon_pools import pool_for
from app.cloud.identity.settings_amazon import amazon_settings
from app.cloud.identity.tables_amazon import CognitoGroup, CognitoMember, CognitoPool, CognitoUser
from app.platforms.email import Email

UNCONFIRMED, CONFIRMED, FORCE_CHANGE = "UNCONFIRMED", "CONFIRMED", "FORCE_CHANGE_PASSWORD"
# The attributes a caller may not set: the id, and the flags the verification code sets.
PROTECTED = frozenset({"sub"})
# The attributes a user may not set for self: the verified flags are set only by a code check.
SELF_PROTECTED = PROTECTED | {"email_verified", "phone_number_verified"}


def _email_of(user: CognitoUser) -> str | None:
    value = user.attributes.get("email")
    return value if isinstance(value, str) and value else None


def user_out(user: CognitoUser) -> dict[str, Any]:
    """A user as UserType gives it, with the MFA fields of the model."""
    values = {"sub": user.sub} | user.attributes
    mfa = bool(user.mfa_on)
    out: dict[str, Any] = {
        "Username": user.username,
        "Attributes": as_list(values),
        "UserCreateDate": epoch(user.created_at),
        "UserLastModifiedDate": epoch(user.updated_at),
        "Enabled": user.enabled,
        "UserStatus": user.status,
        "MFAOptions": [],
    }
    if mfa:
        out["PreferredMfaSetting"] = "SOFTWARE_TOKEN_MFA"
        out["UserMFASettingList"] = ["SOFTWARE_TOKEN_MFA"]
    return out


def _new_attributes(
    values: dict[str, str], protected: frozenset[str] = PROTECTED
) -> dict[str, str]:
    for name in values:
        if name in protected:
            raise invalid(f"The attribute {name} is set by the server and cannot be given.")
    return values


def _temporary_password(policy: Params, given: str | None) -> str:
    if given is not None:
        check_password(policy, given)
        return given
    # Made to pass the default policy: a letter of each kind, a symbol, and a number.
    return f"Aa1!{secrets.token_urlsafe(12)}"


async def _find(ask: Ask, pool: CognitoPool, name: str) -> CognitoUser:
    user = await user_of(ask.session, pool, name)
    if user is None:
        raise Refused("UserNotFoundException", "User does not exist.", 400)
    return user


async def sign_up(ask: Ask) -> dict[str, Any]:
    client, pool = await client_and_pool(ask.session, required(ask.params, "ClientId"))
    username = valid_username(required(ask.params, "Username"))
    secret_hash_ok(ask.call, client, username, optional(ask.params, "SecretHash"))
    values = _new_attributes(attributes(ask.params, "UserAttributes"), SELF_PROTECTED)
    password = optional(ask.params, "Password")
    policy = pool.config.get("Policies", {}).get("PasswordPolicy", {})
    if password is not None:
        check_password(policy, password)
    if await user_of(ask.session, pool, username) is not None:
        if client.config.get("PreventUserExistenceErrors") == "ENABLED":
            # Answered as a new user, so that a name already taken is not revealed.
            return {"UserConfirmed": False, "UserSub": new_sub()}
        raise Refused("UsernameExistsException", "An account with the given username exists.")
    sub = new_sub()
    user = CognitoUser(
        pool_id=pool.id,
        username=username,
        sub=sub,
        password_hash=None if password is None else _hash(password),
        status=UNCONFIRMED,
        attributes=values,
        created_at=ask.now,
        updated_at=ask.now,
    )
    # Two sign-ups of one name may race: the one that loses is refused as taken.
    await add_new(
        ask.session,
        user,
        Refused("UsernameExistsException", "An account with the given username exists."),
    )
    out: dict[str, Any] = {"UserConfirmed": False, "UserSub": sub}
    address = _email_of(user)
    if address is not None:
        out["CodeDeliveryDetails"] = await codes.send(
            ask.call, pool, sub, address, codes.SIGN_UP, "Confirm your account"
        )
    return out


def _hash(password: str) -> str:
    return passwords.hash(password)


async def confirm_sign_up(ask: Ask) -> dict[str, Any]:
    client, pool = await client_and_pool(ask.session, required(ask.params, "ClientId"))
    username = required(ask.params, "Username")
    secret_hash_ok(ask.call, client, username, optional(ask.params, "SecretHash"))
    user = await user_of(ask.session, pool, username)
    if user is None:
        if client.config.get("PreventUserExistenceErrors") == "ENABLED":
            raise Refused("CodeMismatchException", "Invalid verification code provided, try again.")
        raise Refused("UserNotFoundException", "User does not exist.", 400)
    await _confirm(ask, pool, user, required(ask.params, "ConfirmationCode"))
    return {}


async def _confirm(ask: Ask, pool: CognitoPool, user: CognitoUser, code: str) -> None:
    if user.status != UNCONFIRMED:
        raise Refused(
            "NotAuthorizedException",
            f"User cannot be confirmed. Current status is {user.status}",
        )
    await codes.check(ask.call, pool.id, user.sub, codes.SIGN_UP, code)
    user.status = CONFIRMED
    if _email_of(user) is not None:
        user.attributes = user.attributes | {"email_verified": "true"}
    user.updated_at = ask.now


async def resend_confirmation_code(ask: Ask) -> dict[str, Any]:
    client, pool = await client_and_pool(ask.session, required(ask.params, "ClientId"))
    username = required(ask.params, "Username")
    secret_hash_ok(ask.call, client, username, optional(ask.params, "SecretHash"))
    user = await user_of(ask.session, pool, username)
    hidden = client.config.get("PreventUserExistenceErrors") == "ENABLED"
    if user is None or user.status != UNCONFIRMED:
        if hidden:
            # Answered as a sent code would be, so that a name is not revealed.
            return {"CodeDeliveryDetails": codes.blank()}
        raise Refused("UserNotFoundException", "User does not exist.", 400)
    address = _email_of(user)
    if address is None:
        if hidden:
            return {"CodeDeliveryDetails": codes.blank()}
        raise Refused("CodeDeliveryFailureException", "The user has no email to send a code to.")
    details = await codes.send_for(
        ask.call, pool, user.sub, address, codes.SIGN_UP, "Your code", hidden
    )
    return {"CodeDeliveryDetails": details}


async def admin_confirm_sign_up(ask: Ask) -> dict[str, Any]:
    pool = await pool_for(ask, required(ask.params, "UserPoolId"))
    user = await _find(ask, pool, required(ask.params, "Username"))
    if user.status != UNCONFIRMED:
        raise Refused(
            "NotAuthorizedException",
            f"User cannot be confirmed. Current status is {user.status}",
        )
    user.status = CONFIRMED
    user.updated_at = ask.now
    return {}


async def admin_create_user(ask: Ask) -> dict[str, Any]:
    pool = await pool_for(ask, required(ask.params, "UserPoolId"))
    username = valid_username(required(ask.params, "Username"))
    values = _new_attributes(attributes(ask.params, "UserAttributes"))
    mediums = strings(ask.params, "DesiredDeliveryMediums")
    if "SMS" in mediums:
        raise refused_by.sms_refusal()
    action = optional(ask.params, "MessageAction") or "RESEND"
    if action not in ("RESEND", "SUPPRESS"):
        raise invalid("MessageAction must be RESEND or SUPPRESS.")
    policy = pool.config.get("Policies", {}).get("PasswordPolicy", {})
    temporary = _temporary_password(policy, optional(ask.params, "TemporaryPassword"))
    if await user_of(ask.session, pool, username) is not None:
        raise Refused("UsernameExistsException", "User account already exists.")
    user = CognitoUser(
        pool_id=pool.id,
        username=username,
        sub=new_sub(),
        password_hash=_hash(temporary),
        status=FORCE_CHANGE,
        attributes=values,
        created_at=ask.now,
        updated_at=ask.now,
    )
    await add_new(
        ask.session, user, Refused("UsernameExistsException", "User account already exists.")
    )
    address = _email_of(user)
    if action == "RESEND" and address is not None:
        await _invite(ask, address, username, temporary)
    return {"User": user_out(user)}


async def _invite(ask: Ask, address: str, username: str, temporary: str) -> None:
    """Mails the temporary password, as Cognito does for a new account. Refused when mail is off."""
    if not amazon_settings().identity_amazon_email or ask.call.mailer is None:
        raise Refused(
            "CodeDeliveryFailureException",
            "The invitation cannot be sent on this machine: sending mail is off.",
        )
    text = f"Your user name is {username} and your temporary password is {temporary}."
    await ask.call.mailer.send(
        Email(sender=ask.call.settings.email_from, to=address, subject="Welcome", text=text)
    )


async def admin_get_user(ask: Ask) -> dict[str, Any]:
    pool = await pool_for(ask, required(ask.params, "UserPoolId"))
    user = await _find(ask, pool, required(ask.params, "Username"))
    # AdminGetUser names its attribute list UserAttributes; UserType, in the other calls, says
    # Attributes.
    out = user_out(user)
    out["UserAttributes"] = out.pop("Attributes")
    return out


async def admin_delete_user(ask: Ask) -> dict[str, Any]:
    pool = await pool_for(ask, required(ask.params, "UserPoolId"))
    user = await _find(ask, pool, required(ask.params, "Username"))
    await ask.session.delete(user)
    return {}


async def admin_set_user_password(ask: Ask) -> dict[str, Any]:
    pool = await pool_for(ask, required(ask.params, "UserPoolId"))
    user = await _find(ask, pool, required(ask.params, "Username"))
    password = required(ask.params, "Password")
    check_password(pool.config.get("Policies", {}).get("PasswordPolicy", {}), password)
    user.password_hash = _hash(password)
    user.status = CONFIRMED if flag(ask.params, "Permanent") else FORCE_CHANGE
    user.failed_tries = 0
    user.locked_until = None
    user.updated_at = ask.now
    return {}


async def _set_enabled(ask: Ask, enabled: bool) -> dict[str, Any]:
    pool = await pool_for(ask, required(ask.params, "UserPoolId"))
    user = await _find(ask, pool, required(ask.params, "Username"))
    user.enabled = enabled
    user.updated_at = ask.now
    return {}


async def admin_enable_user(ask: Ask) -> dict[str, Any]:
    return await _set_enabled(ask, True)


async def admin_disable_user(ask: Ask) -> dict[str, Any]:
    return await _set_enabled(ask, False)


async def admin_update_user_attributes(ask: Ask) -> dict[str, Any]:
    pool = await pool_for(ask, required(ask.params, "UserPoolId"))
    user = await _find(ask, pool, required(ask.params, "Username"))
    changes = _new_attributes(attributes(ask.params, "UserAttributes"))
    user.attributes = merged(user.attributes, changes)
    user.updated_at = ask.now
    return {}


def merged(current: dict[str, str], changes: dict[str, str]) -> dict[str, str]:
    """New values for the attributes given. A changed email is no longer verified."""
    out = current | changes
    if "email" in changes and changes["email"] != current.get("email"):
        out["email_verified"] = "false"
    return out


async def admin_delete_user_attributes(ask: Ask) -> dict[str, Any]:
    pool = await pool_for(ask, required(ask.params, "UserPoolId"))
    user = await _find(ask, pool, required(ask.params, "Username"))
    names = strings(ask.params, "UserAttributeNames")
    if any(name in PROTECTED for name in names):
        raise invalid("The attribute sub cannot be removed.")
    user.attributes = {k: v for k, v in user.attributes.items() if k not in names}
    user.updated_at = ask.now
    return {}


def _only(user: dict[str, Any], names: set[str]) -> dict[str, Any]:
    """Keeps the attributes asked for, as AttributesToGet says. An empty list keeps them all."""
    if names:
        user["Attributes"] = [a for a in user["Attributes"] if a["Name"] in names]
    return user


async def list_users(ask: Ask) -> dict[str, Any]:
    pool = await pool_for(ask, required(ask.params, "UserPoolId"))
    if ask.params.get("Filter") is not None:
        raise refused_by.feature("Filtered user lists are not built on this machine.")
    limit = whole(ask.params, "Limit", 1, MAX_PAGE)
    if limit is None:
        raise invalid("Limit is required.")
    only = set(strings(ask.params, "AttributesToGet"))
    offset = page_in(ask.call, ask.params.get("PaginationToken"), f"users:{pool.id}")
    rows = await ask.session.scalars(
        select(CognitoUser)
        .where(CognitoUser.pool_id == pool.id)
        .order_by(CognitoUser.id)
        .offset(offset)
        .limit(limit + 1)
    )
    found = list(rows)
    out: dict[str, Any] = {"Users": [_only(user_out(u), only) for u in found[:limit]]}
    if len(found) > limit:
        out["PaginationToken"] = page_out(ask.call, f"users:{pool.id}", offset + limit)
    return out


async def _group(ask: Ask, pool: CognitoPool, name: str) -> CognitoGroup:
    group = await ask.session.scalar(
        select(CognitoGroup).where(CognitoGroup.pool_id == pool.id, CognitoGroup.name == name)
    )
    if group is None:
        raise Refused("ResourceNotFoundException", f"Group {name} does not exist.", 400)
    return group


async def admin_add_user_to_group(ask: Ask) -> dict[str, Any]:
    pool = await pool_for(ask, required(ask.params, "UserPoolId"))
    user = await _find(ask, pool, required(ask.params, "Username"))
    group = await _group(ask, pool, required(ask.params, "GroupName"))
    # Adding a user who is already in the group does nothing, as Cognito does; so does a race.
    await add_new(
        ask.session,
        CognitoMember(pool_id=pool.id, group_name=group.name, sub=user.sub),
        None,
    )
    return {}


async def admin_remove_user_from_group(ask: Ask) -> dict[str, Any]:
    pool = await pool_for(ask, required(ask.params, "UserPoolId"))
    user = await _find(ask, pool, required(ask.params, "Username"))
    group = await _group(ask, pool, required(ask.params, "GroupName"))
    await ask.session.execute(
        delete(CognitoMember).where(
            CognitoMember.pool_id == pool.id,
            CognitoMember.group_name == group.name,
            CognitoMember.sub == user.sub,
        )
    )
    return {}


async def admin_list_groups_for_user(ask: Ask) -> dict[str, Any]:
    pool = await pool_for(ask, required(ask.params, "UserPoolId"))
    user = await _find(ask, pool, required(ask.params, "Username"))
    rows = await ask.session.scalars(
        select(CognitoGroup)
        .join(CognitoMember, CognitoMember.group_name == CognitoGroup.name)
        .where(CognitoMember.pool_id == pool.id, CognitoMember.sub == user.sub)
        .where(CognitoGroup.pool_id == pool.id)
        .order_by(CognitoGroup.name)
    )
    return {"Groups": [group_out(g, pool.id) for g in rows]}


async def list_users_in_group(ask: Ask) -> dict[str, Any]:
    pool = await pool_for(ask, required(ask.params, "UserPoolId"))
    group = await _group(ask, pool, required(ask.params, "GroupName"))
    limit = whole(ask.params, "Limit", 1, MAX_PAGE)
    if limit is None:
        raise invalid("Limit is required.")
    offset = page_in(ask.call, ask.params.get("NextToken"), f"group:{pool.id}:{group.name}")
    rows = await ask.session.scalars(
        select(CognitoUser)
        .join(CognitoMember, CognitoMember.sub == CognitoUser.sub)
        .where(CognitoMember.pool_id == pool.id, CognitoMember.group_name == group.name)
        .where(CognitoUser.pool_id == pool.id)
        .order_by(CognitoUser.id)
        .offset(offset)
        .limit(limit + 1)
    )
    found = list(rows)
    out: dict[str, Any] = {"Users": [user_out(u) for u in found[:limit]]}
    if len(found) > limit:
        token = page_out(ask.call, f"group:{pool.id}:{group.name}", offset + limit)
        out["NextToken"] = token
    return out
