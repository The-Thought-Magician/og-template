"""Oracle Cloud IAM calls on `/20160918`: users, groups, memberships, policies, credentials and MFA.

The request decides the cloud: the path starts with `/20160918/`, which only IAM uses. The server
asks `matches` before the other calls, so it must be exact. Each operation is one row of the table
below; a path with the right shape and another method is refused with the cloud's 405, and a path
that is not in the table is refused with `NotFound`.

The whole service is off until `CLOUD_IDENTITY_ORACLE_ENABLED=true`; before that every call is
refused with a plain sentence.
"""

from collections.abc import Awaitable, Callable, Mapping
from urllib.parse import unquote

from starlette.responses import Response

from app.cloud import auth
from app.cloud.auth import Caller
from app.cloud.call import Call, Refused
from app.cloud.identity import (
    SWITCHED_OFF,
    oracle_groups,
    oracle_keys,
    oracle_mfa,
    oracle_passwords,
    oracle_policies,
    oracle_users,
)
from app.cloud.identity.oracle_common import INTERNAL, OFF, STORE, render

__all__ = ["IDENTITY_OFF", "INTERNAL", "STORE", "answer", "claims", "matches", "render"]

PREFIX = "/20160918/"
# Refused before anything is read, while IDENTITY_ENABLED is off.
IDENTITY_OFF = Refused("NotFound", SWITCHED_OFF, 404)
Handler = Callable[..., Awaitable[Response]]
Table = list[tuple[tuple[str, ...], dict[str, Handler]]]


# The resources this part answers. Oracle's Database API has the same version date, so the
# version alone is not enough: /20160918/autonomousDatabases is the SQL part's.
RESOURCES = frozenset({"users", "groups", "userGroupMemberships", "policies"})


def matches(raw_path: str, headers: Mapping[str, str]) -> bool:
    if not raw_path.startswith(PREFIX):
        return False
    return raw_path[len(PREFIX) :].partition("/")[0] in RESOURCES


def claims(raw_path: str, headers: Mapping[str, str]) -> bool:
    """Whether the request is an IAM call of Oracle. The server asks this before it serves."""
    return matches(raw_path, headers)


async def answer(call: Call) -> Response:
    if not call.settings.identity_oracle.enabled:
        raise OFF
    caller = await auth.oracle_caller(call)
    await oracle_users.check_active(call, caller)
    parts = [unquote(part) for part in call.request.raw_path.split("/")[1:]]
    handler, args = _route(call.request.method, parts[1:])
    return await handler(call, caller, *args)


def _route(method: str, parts: list[str]) -> tuple[Handler, tuple[str, ...]]:
    """The operation of a method and the path segments after the version. `*` takes any one
    segment, and the segments it takes are passed to the operation in order."""
    # A segment that decodes to hold a slash is one segment as sent, so `*` must not take it.
    if any("/" in part for part in parts):
        raise Refused("NotFound", "There is no operation at that path and method.", 404)
    for pattern, handlers in TABLE:
        if len(pattern) != len(parts) or any(
            p not in ("*", s) for p, s in zip(pattern, parts, strict=True)
        ):
            continue
        handler = handlers.get(method)
        if handler is None:
            raise Refused("MethodNotAllowed", "This operation does not take that method.", 405)
        return handler, tuple(s for p, s in zip(pattern, parts, strict=True) if p == "*")
    raise Refused("NotFound", "There is no operation at that path and method.", 404)


async def _create_policy(call: Call, caller: Caller) -> Response:
    return await oracle_policies.create_policy(call, caller, call.settings.identity_oracle)


async def _update_policy(call: Call, caller: Caller, policy: str) -> Response:
    return await oracle_policies.update_policy(call, caller, policy, call.settings.identity_oracle)


async def _create_auth_token(call: Call, caller: Caller, user: str) -> Response:
    return await oracle_keys.create_auth_token(call, caller, user, call.settings.identity_oracle)


async def _activate(call: Call, caller: Caller, user: str, device: str) -> Response:
    return await oracle_mfa.activate(call, caller, user, device, call.settings.identity_oracle)


USERS: Table = [
    (("users",), {"GET": oracle_users.list_users, "POST": oracle_users.create_user}),
    (
        ("users", "*"),
        {
            "GET": oracle_users.get_user,
            "PUT": oracle_users.update_user,
            "DELETE": oracle_users.delete_user,
        },
    ),
    (("users", "*", "state"), {"PUT": oracle_users.update_state}),
    (("users", "*", "capabilities"), {"PUT": oracle_users.update_capabilities}),
    (
        ("users", "*", "apiKeys"),
        {"GET": oracle_keys.list_api_keys, "POST": oracle_keys.upload_api_key},
    ),
    (("users", "*", "apiKeys", "*"), {"DELETE": oracle_keys.delete_api_key}),
    (
        ("users", "*", "authTokens"),
        {"GET": oracle_keys.list_auth_tokens, "POST": _create_auth_token},
    ),
    (
        ("users", "*", "authTokens", "*"),
        {"PUT": oracle_keys.update_auth_token, "DELETE": oracle_keys.delete_auth_token},
    ),
    (
        ("users", "*", "customerSecretKeys"),
        {
            "GET": oracle_keys.list_customer_secret_keys,
            "POST": oracle_keys.create_customer_secret_key,
        },
    ),
    (
        ("users", "*", "customerSecretKeys", "*"),
        {
            "PUT": oracle_keys.update_customer_secret_key,
            "DELETE": oracle_keys.delete_customer_secret_key,
        },
    ),
    (
        ("users", "*", "smtpCredentials"),
        {"GET": oracle_passwords.list_smtp, "POST": oracle_passwords.create_smtp},
    ),
    (
        ("users", "*", "smtpCredentials", "*"),
        {"PUT": oracle_passwords.update_smtp, "DELETE": oracle_passwords.delete_smtp},
    ),
    (
        ("users", "*", "dbCredentials"),
        {"GET": oracle_passwords.list_db, "POST": oracle_passwords.create_db},
    ),
    (("users", "*", "dbCredentials", "*"), {"DELETE": oracle_passwords.delete_db}),
    (
        ("users", "*", "swiftPasswords"),
        {"GET": oracle_passwords.list_swift, "POST": oracle_passwords.create_swift},
    ),
    (
        ("users", "*", "swiftPasswords", "*"),
        {"PUT": oracle_passwords.update_swift, "DELETE": oracle_passwords.delete_swift},
    ),
    (
        ("users", "*", "oauth2ClientCredentials"),
        {"GET": oracle_passwords.list_oauth, "POST": oracle_passwords.create_oauth},
    ),
    (
        ("users", "*", "oauth2ClientCredentials", "*"),
        {"PUT": oracle_passwords.update_oauth, "DELETE": oracle_passwords.delete_oauth},
    ),
    (
        ("users", "*", "uiPassword"),
        {
            "GET": oracle_passwords.get_ui_password_information,
            "POST": oracle_passwords.create_or_reset_ui_password,
        },
    ),
    (
        ("users", "*", "mfaTotpDevices"),
        {"GET": oracle_mfa.list_devices, "POST": oracle_mfa.create_device},
    ),
    (
        ("users", "*", "mfaTotpDevices", "*"),
        {"GET": oracle_mfa.get_device, "DELETE": oracle_mfa.delete_device},
    ),
    (
        ("users", "*", "mfaTotpDevices", "*", "actions", "generateSeed"),
        {"POST": oracle_mfa.generate_seed},
    ),
    (
        ("users", "*", "mfaTotpDevices", "*", "actions", "activate"),
        {"POST": _activate},
    ),
]

GROUPS: Table = [
    (("groups",), {"GET": oracle_groups.list_groups, "POST": oracle_groups.create_group}),
    (
        ("groups", "*"),
        {
            "GET": oracle_groups.get_group,
            "PUT": oracle_groups.update_group,
            "DELETE": oracle_groups.delete_group,
        },
    ),
    (
        ("userGroupMemberships",),
        {"GET": oracle_groups.list_memberships, "POST": oracle_groups.add_membership},
    ),
    (
        ("userGroupMemberships", "*"),
        {"GET": oracle_groups.get_membership, "DELETE": oracle_groups.remove_membership},
    ),
]

POLICIES: Table = [
    (("policies",), {"GET": oracle_policies.list_policies, "POST": _create_policy}),
    (
        ("policies", "*"),
        {
            "GET": oracle_policies.get_policy,
            "PUT": _update_policy,
            "DELETE": oracle_policies.delete_policy,
        },
    ),
]

TABLE: Table = USERS + GROUPS + POLICIES
