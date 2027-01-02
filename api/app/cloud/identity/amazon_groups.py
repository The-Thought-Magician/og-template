"""Cognito groups, the tags of pools and identity pools, and the MFA settings of a user pool.

A group holds the users listed in CognitoMember. Tags live in the pool's own settings, under
Cognito's names. Only the software token (TOTP) MFA is built; SMS, email codes and passkeys are
refused with a plain sentence, as the pool settings are.
"""

from typing import Any

from sqlalchemy import delete, select

from app.cloud.call import Refused
from app.cloud.identity import amazon_refused as refused_by
from app.cloud.identity.amazon_common import (
    MAX_PAGE,
    Ask,
    Params,
    add_new,
    epoch,
    invalid,
    mapping,
    not_found,
    optional,
    owned,
    page_in,
    page_out,
    required,
    strings,
    whole,
)
from app.cloud.identity.amazon_pools import MFA_MODES, pool_for
from app.cloud.identity.tables_amazon import (
    CognitoGroup,
    CognitoIdentityPool,
    CognitoMember,
    CognitoPool,
)

# Tags one resource may hold, as Cognito allows.
MAX_TAGS = 50


def group_out(group: CognitoGroup, pool_id: str) -> dict[str, Any]:
    config = group.config
    return {
        "GroupName": group.name,
        "UserPoolId": pool_id,
        "Description": config.get("Description"),
        "RoleArn": config.get("RoleArn"),
        "Precedence": config.get("Precedence"),
        "LastModifiedDate": epoch(group.updated_at),
        "CreationDate": epoch(group.created_at),
    }


def _group_config(params: Params) -> Params:
    config: Params = {}
    if params.get("Description") is not None:
        config["Description"] = required(params, "Description")
    if params.get("RoleArn") is not None:
        config["RoleArn"] = required(params, "RoleArn")
    precedence = whole(params, "Precedence", 0, 2**31 - 1)
    if precedence is not None:
        config["Precedence"] = precedence
    return config


async def _group_of(ask: Ask, pool_id: str, name: str) -> CognitoGroup:
    group = await ask.session.scalar(
        select(CognitoGroup).where(CognitoGroup.pool_id == pool_id, CognitoGroup.name == name)
    )
    if group is None:
        raise not_found(f"Group {name}")
    return group


async def create_group(ask: Ask) -> dict[str, Any]:
    pool = await pool_for(ask, required(ask.params, "UserPoolId"))
    name = required(ask.params, "GroupName")
    config = _group_config(ask.params)
    existing = await ask.session.scalar(
        select(CognitoGroup).where(CognitoGroup.pool_id == pool.id, CognitoGroup.name == name)
    )
    if existing is not None:
        raise Refused("GroupExistsException", "A group with that name already exists.", 400)
    group = CognitoGroup(
        pool_id=pool.id, name=name, config=config, created_at=ask.now, updated_at=ask.now
    )
    await add_new(
        ask.session,
        group,
        Refused("GroupExistsException", "A group with that name already exists.", 400),
    )
    return {"Group": group_out(group, pool.id)}


async def get_group(ask: Ask) -> dict[str, Any]:
    pool = await pool_for(ask, required(ask.params, "UserPoolId"))
    group = await _group_of(ask, pool.id, required(ask.params, "GroupName"))
    return {"Group": group_out(group, pool.id)}


async def update_group(ask: Ask) -> dict[str, Any]:
    pool = await pool_for(ask, required(ask.params, "UserPoolId"))
    group = await _group_of(ask, pool.id, required(ask.params, "GroupName"))
    group.config = group.config | _group_config(ask.params)
    group.updated_at = ask.now
    return {"Group": group_out(group, pool.id)}


async def delete_group(ask: Ask) -> dict[str, Any]:
    pool = await pool_for(ask, required(ask.params, "UserPoolId"))
    group = await _group_of(ask, pool.id, required(ask.params, "GroupName"))
    await ask.session.execute(
        delete(CognitoMember).where(
            CognitoMember.pool_id == pool.id, CognitoMember.group_name == group.name
        )
    )
    await ask.session.delete(group)
    return {}


async def list_groups(ask: Ask) -> dict[str, Any]:
    pool = await pool_for(ask, required(ask.params, "UserPoolId"))
    limit = whole(ask.params, "Limit", 0, MAX_PAGE)
    if limit is None:
        limit = MAX_PAGE
    offset = page_in(ask.call, ask.params.get("NextToken"), f"groups:{pool.id}")
    rows = await ask.session.scalars(
        select(CognitoGroup)
        .where(CognitoGroup.pool_id == pool.id)
        .order_by(CognitoGroup.name)
        .offset(offset)
        .limit(limit + 1)
    )
    found = list(rows)
    out: dict[str, Any] = {"Groups": [group_out(g, pool.id) for g in found[:limit]]}
    # A limit of 0 moves the list on by nothing, so it gives no token for the same empty page.
    if limit and len(found) > limit:
        out["NextToken"] = page_out(ask.call, f"groups:{pool.id}", offset + limit)
    return out


async def _tagged(ask: Ask, arn: str) -> tuple[Any, dict[str, Any]]:
    """The pool an ARN names, with the tags it holds. Identity pools are looked up too."""
    parts = arn.split(":")
    if len(parts) >= 6 and parts[2] == "cognito-idp" and "/" in parts[5]:
        pool = await pool_for(ask, arn.rsplit("/", 1)[1])
        return pool, dict(pool.config.get("UserPoolTags", {}))
    if len(parts) >= 6 and parts[2] == "cognito-identity" and "/" in parts[5]:
        pool_id = arn.rsplit("/", 1)[1]
        row = await ask.session.get(CognitoIdentityPool, pool_id)
        if row is None:
            raise not_found(f"Identity pool {pool_id}")
        owned(ask.caller, row.owner_key, row.name, f"Identity pool {pool_id}")
        return row, dict(row.config.get("IdentityPoolTags", {}))
    raise not_found(f"Resource {arn}")


async def tag_resource(ask: Ask) -> dict[str, Any]:
    arn = required(ask.params, "ResourceArn")
    row, tags = await _tagged(ask, arn)
    tags.update(mapping(ask.params, "Tags"))
    if len(tags) > MAX_TAGS:
        raise invalid(f"A resource may hold at most {MAX_TAGS} tags.")
    row.config = row.config | {_tag_key(row): tags}
    return {}


async def untag_resource(ask: Ask) -> dict[str, Any]:
    arn = required(ask.params, "ResourceArn")
    row, tags = await _tagged(ask, arn)
    for key in strings(ask.params, "TagKeys"):
        tags.pop(key, None)
    row.config = row.config | {_tag_key(row): tags}
    return {}


async def list_tags(ask: Ask) -> dict[str, Any]:
    _, tags = await _tagged(ask, required(ask.params, "ResourceArn"))
    return {"Tags": tags}


def _tag_key(row: Any) -> str:
    return "IdentityPoolTags" if isinstance(row, CognitoIdentityPool) else "UserPoolTags"


async def get_mfa_config(ask: Ask) -> dict[str, Any]:
    pool = await pool_for(ask, required(ask.params, "UserPoolId"))
    return _mfa_out(pool)


def _mfa_out(pool: CognitoPool) -> dict[str, Any]:
    software = pool.config.get("SoftwareTokenMfaConfiguration", {"Enabled": False})
    return {
        "MfaConfiguration": pool.config.get("MfaConfiguration", "OFF"),
        "SoftwareTokenMfaConfiguration": software,
    }


async def set_mfa_config(ask: Ask) -> dict[str, Any]:
    pool = await pool_for(ask, required(ask.params, "UserPoolId"))
    if "SmsMfaConfiguration" in ask.params:
        raise refused_by.sms_refusal()
    if "EmailMfaConfiguration" in ask.params:
        raise refused_by.feature(refused_by.EMAIL_OTP)
    if "WebAuthnConfiguration" in ask.params:
        raise refused_by.feature(refused_by.WEBAUTHN)
    mode = optional(ask.params, "MfaConfiguration")
    if mode is not None and mode not in MFA_MODES:
        raise invalid("MfaConfiguration must be OFF, ON or OPTIONAL.")
    software = ask.params.get("SoftwareTokenMfaConfiguration")
    if software is not None:
        if not isinstance(software, dict) or not isinstance(software.get("Enabled"), bool):
            raise invalid("SoftwareTokenMfaConfiguration needs a true or false Enabled.")
        enabled = {"Enabled": software["Enabled"]}
        pool.config = pool.config | {"SoftwareTokenMfaConfiguration": enabled}
    if mode is not None:
        pool.config = pool.config | {"MfaConfiguration": mode}
    pool.updated_at = ask.now
    return _mfa_out(pool)
