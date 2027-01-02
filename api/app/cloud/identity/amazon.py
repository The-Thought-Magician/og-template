"""Amazon Cognito on this machine: user pools, identity pools, and the key set of each user pool.

The request decides which part answers:

- `X-Amz-Target: AWSCognitoIdentityProviderService.<Op>` is a user pool call.
- `X-Amz-Target: AWSCognitoIdentityService.<Op>` is an identity pool call.
- `GET /<pool id>/.well-known/jwks.json` is the public key set that checks a pool's tokens.

Each call is JSON, in the shape the cloud's client reads: the answer is the output as JSON, and a
refusal is `{"__type": ..., "message": ...}` with the error name in `x-amzn-errortype`. A call that
needs a SigV4 signature is checked first, with the key that signed it. Operations this machine does
not serve are refused by amazon_refused.py, with the reason.

The handler table below is the whole list of operations this part runs; anything else is refused.
"""

import json
import re
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass
from typing import Any

from starlette.responses import Response

from app.cloud import auth
from app.cloud.call import Call, Refused
from app.cloud.identity import SWITCHED_OFF
from app.cloud.identity import amazon_auth as sign_in
from app.cloud.identity import amazon_clients as clients
from app.cloud.identity import amazon_groups as groups
from app.cloud.identity import amazon_identity as identity
from app.cloud.identity import amazon_pools as pools
from app.cloud.identity import amazon_refused as refused_by
from app.cloud.identity import amazon_self as mine
from app.cloud.identity import amazon_users as users
from app.cloud.identity.amazon_auth import key_of
from app.cloud.identity.amazon_common import Ask, pool_of
from app.cloud.identity.amazon_tokens import jwk

PROVIDER = "AWSCognitoIdentityProviderService."
IDENTITY = "AWSCognitoIdentityService."
SERVICE_PROVIDER = "cognito-idp"
SERVICE_IDENTITY = "cognito-identity"
JSON_TYPE = "application/x-amz-json-1.1"
JWKS = re.compile(r"/(?P<pool>[\w-]+_[0-9a-zA-Z]+)/\.well-known/jwks\.json")
INTERNAL = Refused("InternalErrorException", "An error occurred on the server side.", 500)
STORE = Refused("InvalidParameterException", "A value holds a character that cannot be stored.")
IDENTITY_OFF = Refused("ServiceUnavailableException", SWITCHED_OFF, 503)
Handler = Callable[[Ask], Awaitable[dict[str, Any]]]


@dataclass(frozen=True)
class Op:
    handler: Handler
    # True: the call is signed (SigV4), and its caller is the key that signed it.
    signed: bool


def _admin(handler: Handler) -> Op:
    return Op(handler, signed=True)


def _open(handler: Handler) -> Op:
    return Op(handler, signed=False)


USER_POOL_OPS: dict[str, Op] = {
    "CreateUserPool": _admin(pools.create_user_pool),
    "DescribeUserPool": _admin(pools.describe_user_pool),
    "UpdateUserPool": _admin(pools.update_user_pool),
    "DeleteUserPool": _admin(pools.delete_user_pool),
    "ListUserPools": _admin(pools.list_user_pools),
    "CreateUserPoolClient": _admin(clients.create_user_pool_client),
    "DescribeUserPoolClient": _admin(clients.describe_user_pool_client),
    "UpdateUserPoolClient": _admin(clients.update_user_pool_client),
    "DeleteUserPoolClient": _admin(clients.delete_user_pool_client),
    "ListUserPoolClients": _admin(clients.list_user_pool_clients),
    "CreateGroup": _admin(groups.create_group),
    "GetGroup": _admin(groups.get_group),
    "UpdateGroup": _admin(groups.update_group),
    "DeleteGroup": _admin(groups.delete_group),
    "ListGroups": _admin(groups.list_groups),
    "GetUserPoolMfaConfig": _admin(groups.get_mfa_config),
    "SetUserPoolMfaConfig": _admin(groups.set_mfa_config),
    "TagResource": _admin(groups.tag_resource),
    "UntagResource": _admin(groups.untag_resource),
    "ListTagsForResource": _admin(groups.list_tags),
    "AdminCreateUser": _admin(users.admin_create_user),
    "AdminGetUser": _admin(users.admin_get_user),
    "AdminDeleteUser": _admin(users.admin_delete_user),
    "AdminSetUserPassword": _admin(users.admin_set_user_password),
    "AdminEnableUser": _admin(users.admin_enable_user),
    "AdminDisableUser": _admin(users.admin_disable_user),
    "AdminUpdateUserAttributes": _admin(users.admin_update_user_attributes),
    "AdminDeleteUserAttributes": _admin(users.admin_delete_user_attributes),
    "AdminConfirmSignUp": _admin(users.admin_confirm_sign_up),
    "AdminAddUserToGroup": _admin(users.admin_add_user_to_group),
    "AdminRemoveUserFromGroup": _admin(users.admin_remove_user_from_group),
    "AdminListGroupsForUser": _admin(users.admin_list_groups_for_user),
    "ListUsers": _admin(users.list_users),
    "ListUsersInGroup": _admin(users.list_users_in_group),
    "AdminInitiateAuth": _admin(sign_in.admin_initiate_auth),
    "AdminRespondToAuthChallenge": _admin(sign_in.admin_respond_to_auth_challenge),
    "AdminUserGlobalSignOut": _admin(sign_in.admin_user_global_sign_out),
    "AdminSetUserMFAPreference": _admin(mine.admin_set_user_mfa_preference),
    "SignUp": _open(users.sign_up),
    "ConfirmSignUp": _open(users.confirm_sign_up),
    "ResendConfirmationCode": _open(users.resend_confirmation_code),
    "InitiateAuth": _open(sign_in.initiate_auth),
    "RespondToAuthChallenge": _open(sign_in.respond_to_auth_challenge),
    "GetTokensFromRefreshToken": _open(sign_in.refresh_tokens),
    "RevokeToken": _open(sign_in.revoke_token),
    "GlobalSignOut": _open(sign_in.global_sign_out),
    "ForgotPassword": _open(sign_in.forgot_password),
    "ConfirmForgotPassword": _open(sign_in.confirm_forgot_password),
    "GetUser": _open(mine.get_user),
    "DeleteUser": _open(mine.delete_user),
    "UpdateUserAttributes": _open(mine.update_user_attributes),
    "DeleteUserAttributes": _open(mine.delete_user_attributes),
    "GetUserAttributeVerificationCode": _open(mine.get_user_attribute_verification_code),
    "VerifyUserAttribute": _open(mine.verify_user_attribute),
    "ChangePassword": _open(mine.change_password),
    "AssociateSoftwareToken": _open(mine.associate_software_token),
    "VerifySoftwareToken": _open(mine.verify_software_token),
    "SetUserMFAPreference": _open(mine.set_user_mfa_preference),
}

IDENTITY_OPS: dict[str, Op] = {
    "CreateIdentityPool": _admin(identity.create_identity_pool),
    "DescribeIdentityPool": _admin(identity.describe_identity_pool),
    "UpdateIdentityPool": _admin(identity.update_identity_pool),
    "DeleteIdentityPool": _admin(identity.delete_identity_pool),
    "ListIdentityPools": _admin(identity.list_identity_pools),
    "DescribeIdentity": _admin(identity.describe_identity),
    "ListIdentities": _admin(identity.list_identities),
    "DeleteIdentities": _admin(identity.delete_identities),
    "SetIdentityPoolRoles": _admin(identity.set_identity_pool_roles),
    "GetIdentityPoolRoles": _admin(identity.get_identity_pool_roles),
    "TagResource": _admin(groups.tag_resource),
    "UntagResource": _admin(groups.untag_resource),
    "ListTagsForResource": _admin(groups.list_tags),
    "GetId": _open(identity.get_id),
    "GetOpenIdToken": _open(identity.get_open_id_token),
    "UnlinkIdentity": _open(identity.unlink_identity),
}


def matches(raw_path: str, headers: Mapping[str, str]) -> bool:
    target = headers.get("x-amz-target", "")
    if target.startswith((PROVIDER, IDENTITY)):
        return True
    return JWKS.fullmatch(raw_path) is not None


def _params(body: bytes) -> dict[str, Any]:
    if not body.strip():
        return {}
    try:
        data: object = json.loads(body)
    except (ValueError, RecursionError):
        data = None
    if not isinstance(data, dict):
        raise Refused("SerializationException", "The request body is not a JSON object.")
    return data


def _table_of(target: str) -> tuple[str, dict[str, Op], str]:
    if target.startswith(PROVIDER):
        return SERVICE_PROVIDER, USER_POOL_OPS, target[len(PROVIDER) :]
    return SERVICE_IDENTITY, IDENTITY_OPS, target[len(IDENTITY) :]


async def _key_set(call: Call) -> Response:
    match = JWKS.fullmatch(call.request.raw_path)
    if match is None:
        raise Refused("InvalidAction", "This address is not a key set of this machine.", 400)
    pool = await pool_of(call.session, match["pool"])
    keys = {"keys": [jwk(key_of(pool))]}
    headers = {"cache-control": "max-age=3600"}
    return Response(json.dumps(keys), 200, headers=headers, media_type="application/json")


async def answer(call: Call) -> Response:
    request = call.request
    if request.method == "GET":
        return await _key_set(call)
    target = request.headers.get("x-amz-target", "")
    if not target.startswith((PROVIDER, IDENTITY)):
        raise Refused("InvalidAction", "This call is not an Amazon Cognito call.", 400)
    service, table, name = _table_of(target)
    op = table.get(name)
    if op is None:
        raise refused_by.refused(name)
    caller = await auth.amazon_caller(call, service) if op.signed else None
    result = await op.handler(Ask(call, caller, _params(request.body)))
    headers = {"x-amzn-requestid": request.request_id}
    return Response(json.dumps(result), 200, headers=headers, media_type=JSON_TYPE)


def render(refused: Refused, request_id: str) -> Response:
    body = {"__type": refused.code, "message": refused.message}
    headers = {"x-amzn-errortype": refused.code, "x-amzn-requestid": request_id}
    return Response(json.dumps(body), refused.status, headers=headers, media_type=JSON_TYPE)
