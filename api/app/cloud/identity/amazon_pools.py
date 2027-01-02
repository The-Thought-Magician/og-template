"""Cognito user pools: their creation, settings, listing and deletion.

These are admin calls. Each is signed, and a key sees only the pools its own key made, under its
own name prefix. A pool keeps Cognito's settings as Cognito names them, in `config`. A setting
this machine cannot run (Lambda triggers, SMS, advanced security and the like) is refused when
it is given, so a pool never holds a setting that is then ignored. Clients, groups, tags and MFA
settings are in amazon_clients.py and amazon_groups.py.
"""

from typing import Any

from sqlalchemy import false, func, select

from app.cloud.auth import Caller, server_secret
from app.cloud.call import Refused
from app.cloud.identity import amazon_refused as refused_by
from app.cloud.identity.amazon_common import (
    MAX_PAGE,
    Ask,
    Params,
    epoch,
    invalid,
    lock_pool_count,
    new_pool_id,
    owned,
    page_in,
    page_out,
    pool_arn,
    pool_of,
    required,
    whole,
)
from app.cloud.identity.amazon_tokens import new_key
from app.cloud.identity.settings_amazon import amazon_settings
from app.cloud.identity.tables_amazon import CognitoPool

# The settings of a user pool, as CreateUserPool names them. Any other name is refused.
POOL_SETTINGS = frozenset(
    {
        "PoolName",
        "Policies",
        "DeletionProtection",
        "LambdaConfig",
        "AutoVerifiedAttributes",
        "AliasAttributes",
        "UsernameAttributes",
        "SmsVerificationMessage",
        "EmailVerificationMessage",
        "EmailVerificationSubject",
        "VerificationMessageTemplate",
        "SmsAuthenticationMessage",
        "MfaConfiguration",
        "UserAttributeUpdateSettings",
        "DeviceConfiguration",
        "EmailConfiguration",
        "SmsConfiguration",
        "UserPoolTags",
        "AdminCreateUserConfig",
        "Schema",
        "UserPoolAddOns",
        "DcrConfiguration",
        "UsernameConfiguration",
        "AccountRecoverySetting",
        "UserPoolTier",
        "KeyConfiguration",
        "IssuerConfiguration",
        "AcrConfiguration",
    }
)
MFA_MODES = frozenset({"OFF", "ON", "OPTIONAL"})


def _settings_of(params: Params, allowed: frozenset[str]) -> Params:
    unknown = sorted(set(params) - allowed)
    if unknown:
        raise invalid(f"{unknown[0]} is not a setting of this call.")
    return dict(params)


def _refuse_features(config: Params) -> None:
    """Settings that need a part of Cognito this machine does not have."""
    if config.get("LambdaConfig"):
        raise refused_by.triggers_refusal()
    sms = ("SmsConfiguration", "SmsVerificationMessage", "SmsAuthenticationMessage")
    if any(name in config for name in sms):
        raise refused_by.sms_refusal()
    addons = config.get("UserPoolAddOns")
    if isinstance(addons, dict) and addons.get("AdvancedSecurityMode", "OFF") != "OFF":
        raise refused_by.feature(refused_by.RISK)
    for name, text in refused_by.FEATURES.items():
        if config.get(name):
            raise refused_by.feature(text)


def _check_pool_values(config: Params) -> None:
    mode = config.get("MfaConfiguration")
    if mode is not None and mode not in MFA_MODES:
        raise invalid("MfaConfiguration must be OFF, ON or OPTIONAL.")
    delete = config.get("DeletionProtection")
    if delete is not None and delete not in ("ACTIVE", "INACTIVE"):
        raise invalid("DeletionProtection must be ACTIVE or INACTIVE.")
    for name in ("AutoVerifiedAttributes", "UsernameAttributes"):
        values = config.get(name, [])
        if not isinstance(values, list):
            raise invalid(f"{name} must be a list.")
        if "phone_number" in values:
            raise refused_by.sms_refusal()
        if not set(values) <= {"email"}:
            raise invalid(f"{name} can only hold email on this machine.")
    if config.get("Policies") is not None and not isinstance(config["Policies"], dict):
        raise invalid("Policies must be a structure.")


def _pool_out(pool: CognitoPool, settings: Any) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for key, value in pool.config.items():
        out["SchemaAttributes" if key == "Schema" else key] = value
    out.setdefault("LambdaConfig", {})
    out |= {
        "Id": pool.id,
        "Name": pool.name,
        "Arn": pool_arn(settings, pool.id),
        "Status": "Enabled",
        "CreationDate": epoch(pool.created_at),
        "LastModifiedDate": epoch(pool.updated_at),
    }
    return out


def _summary(pool: CognitoPool) -> dict[str, Any]:
    return {
        "Id": pool.id,
        "Name": pool.name,
        "Status": "Enabled",
        "CreationDate": epoch(pool.created_at),
        "LastModifiedDate": epoch(pool.updated_at),
    }


async def pool_for(ask: Ask, pool_id: str) -> CognitoPool:
    """The pool, when the caller may see it. Another key's pool is reported as not existing."""
    pool = await pool_of(ask.session, pool_id)
    owned(ask.caller, pool.owner_key, pool.name, f"User pool {pool_id}")
    return pool


def _under(caller: Caller, column: Any) -> Any:
    """The names a key may use, as a SQL condition; no prefix means none."""
    if caller.identity_prefix is None:
        return false()
    return column.startswith(caller.identity_prefix, autoescape=True)


def _signed(ask: Ask) -> Caller:
    # Every pool call that gets here is an admin call, which the door signs before it runs.
    assert ask.caller is not None
    return ask.caller


async def create_user_pool(ask: Ask) -> dict[str, Any]:
    caller = _signed(ask)
    config = _settings_of(ask.params, POOL_SETTINGS)
    name = required(config, "PoolName")
    config.pop("PoolName")
    if not caller.may_use_identity(name):
        raise invalid("This key may not make a user pool with that name.")
    _refuse_features(config)
    _check_pool_values(config)
    settings = ask.call.settings
    await lock_pool_count(ask.session, caller.key_id, "pools")
    made = await ask.session.scalar(
        select(func.count()).select_from(CognitoPool).where(CognitoPool.owner_key == caller.key_id)
    )
    if (made or 0) >= amazon_settings().identity_amazon_pool_limit:
        raise Refused("LimitExceededException", "This key has made as many user pools as it may.")
    key = new_key(server_secret(settings))
    pool = CognitoPool(
        id=new_pool_id(settings.cloud_region),
        name=name,
        owner_key=caller.key_id,
        config=config,
        key_id=key.key_id,
        signing_key=key.sealed,
        public_key=key.public_pem,
        created_at=ask.now,
        updated_at=ask.now,
    )
    ask.session.add(pool)
    await ask.session.flush()
    return {"UserPool": _pool_out(pool, settings)}


async def describe_user_pool(ask: Ask) -> dict[str, Any]:
    pool = await pool_for(ask, required(ask.params, "UserPoolId"))
    return {"UserPool": _pool_out(pool, ask.call.settings)}


# Chosen when the pool is made: UpdateUserPool does not take them, so they stay as they are.
CREATE_ONLY = frozenset(
    {"Schema", "AliasAttributes", "UsernameAttributes", "UsernameConfiguration"}
)


async def update_user_pool(ask: Ask) -> dict[str, Any]:
    pool = await pool_for(ask, required(ask.params, "UserPoolId"))
    body = {k: v for k, v in ask.params.items() if k != "UserPoolId"}
    changes = _settings_of(body, POOL_SETTINGS)
    _refuse_features(changes)
    _check_pool_values(changes)
    if "PoolName" in changes:
        name = required(changes, "PoolName")
        # A key may rename a pool only to a name under its own prefix, or the pool would leave it.
        if not _signed(ask).may_use_identity(name):
            raise invalid("This key may not name a user pool that way.")
        pool.name = name
        del changes["PoolName"]
    # As the docs say, a setting that is not sent is set to its default.
    kept = {k: v for k, v in pool.config.items() if k in CREATE_ONLY}
    pool.config = {k: v for k, v in changes.items() if k not in CREATE_ONLY} | kept
    pool.updated_at = ask.now
    return {}


async def delete_user_pool(ask: Ask) -> dict[str, Any]:
    pool = await pool_for(ask, required(ask.params, "UserPoolId"))
    if pool.config.get("DeletionProtection") == "ACTIVE":
        raise invalid("Deletion protection is on for this user pool; turn it off first.")
    await ask.session.delete(pool)
    return {}


async def list_user_pools(ask: Ask) -> dict[str, Any]:
    limit = whole(ask.params, "MaxResults", 1, MAX_PAGE)
    if limit is None:
        raise invalid("MaxResults is required.")
    offset = page_in(ask.call, ask.params.get("NextToken"), "pools")
    caller = _signed(ask)
    rows = await ask.session.scalars(
        select(CognitoPool)
        .where(CognitoPool.owner_key == caller.key_id, _under(caller, CognitoPool.name))
        .order_by(CognitoPool.id)
        .offset(offset)
        .limit(limit + 1)
    )
    found = list(rows)
    out: dict[str, Any] = {"UserPools": [_summary(pool) for pool in found[:limit]]}
    if len(found) > limit:
        out["NextToken"] = page_out(ask.call, "pools", offset + limit)
    return out
