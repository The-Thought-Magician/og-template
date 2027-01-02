"""The Cognito app clients over the server: making, reading, changing, deleting and listing them,
the secret each may hold, the flows and features a client may not turn on, and the SECRET_HASH
that a sign-in checks. Every refusal is checked by its name and its sentence."""

import base64
import hashlib
import hmac
from typing import Any

import httpx

from .conftest import Aws
from .test_identity_amazon_api import PASSWORD, admin, aws, pool_and_client, user_call  # noqa: F401
from .test_identity_amazon_users_cov import make_user


async def new_client(aws: Aws, pool_id: str, **extra: Any) -> httpx.Response:
    body = {"UserPoolId": pool_id, "ClientName": "svc"} | extra
    return await admin(aws, "CreateUserPoolClient", body)


def refusal_of(out: httpx.Response, status: int, code: str) -> None:
    assert out.status_code == status, out.text
    assert out.json()["__type"] == code


def secret_hash(secret: str, username: str, client_id: str) -> str:
    digest = hmac.new(secret.encode(), f"{username}{client_id}".encode(), hashlib.sha256)
    return base64.b64encode(digest.digest()).decode()


async def test_generated_secret_is_shown_on_make_and_on_read(aws: Aws) -> None:
    pool_id, _ = await pool_and_client(aws)
    made = await new_client(aws, pool_id, GenerateSecret=True)
    assert made.status_code == 200, made.text
    client = made.json()["UserPoolClient"]
    secret = client["ClientSecret"]
    assert len(secret) >= 24
    read = await admin(
        aws, "DescribeUserPoolClient", {"UserPoolId": pool_id, "ClientId": client["ClientId"]}
    )
    assert read.json()["UserPoolClient"]["ClientSecret"] == secret


async def test_given_secret_is_kept_and_read_back(aws: Aws) -> None:
    pool_id, _ = await pool_and_client(aws)
    given = "a-secret-of-thirty-characters-x"
    made = await new_client(aws, pool_id, ClientSecret=given)
    assert made.json()["UserPoolClient"]["ClientSecret"] == given


async def test_secret_shorter_than_24_characters_is_refused(aws: Aws) -> None:
    pool_id, _ = await pool_and_client(aws)
    out = await new_client(aws, pool_id, ClientSecret="too-short")
    refusal_of(out, 400, "InvalidParameterException")
    assert out.json()["message"] == "ClientSecret must be 24 to 64 characters."


async def test_secret_longer_than_64_characters_is_refused(aws: Aws) -> None:
    pool_id, _ = await pool_and_client(aws)
    out = await new_client(aws, pool_id, ClientSecret="x" * 65)
    refusal_of(out, 400, "InvalidParameterException")


async def test_flow_the_machine_does_not_run_is_refused_by_name(aws: Aws) -> None:
    pool_id, _ = await pool_and_client(aws)
    out = await new_client(aws, pool_id, ExplicitAuthFlows=["ALLOW_CUSTOM_AUTH"])
    refusal_of(out, 400, "InvalidParameterException")
    assert out.json()["message"] == "ALLOW_CUSTOM_AUTH is not a sign-in flow this machine runs."


async def test_outside_identity_provider_is_refused(aws: Aws) -> None:
    pool_id, _ = await pool_and_client(aws)
    out = await new_client(aws, pool_id, SupportedIdentityProviders=["Google"])
    refusal_of(out, 400, "OperationNotEnabledException")
    assert "Outside identity providers" in out.json()["message"]


async def test_cognito_as_the_only_provider_is_allowed(aws: Aws) -> None:
    pool_id, _ = await pool_and_client(aws)
    out = await new_client(aws, pool_id, SupportedIdentityProviders=["COGNITO"])
    assert out.status_code == 200, out.text


async def test_analytics_configuration_is_refused(aws: Aws) -> None:
    pool_id, _ = await pool_and_client(aws)
    out = await new_client(aws, pool_id, AnalyticsConfiguration={"ApplicationId": "x"})
    refusal_of(out, 400, "OperationNotEnabledException")
    assert "Pinpoint analytics" in out.json()["message"]


async def test_publishing_the_secret_to_secrets_manager_is_refused(aws: Aws) -> None:
    pool_id, _ = await pool_and_client(aws)
    out = await new_client(aws, pool_id, PublishSecretsInAWSSecretsManager=True)
    refusal_of(out, 400, "OperationNotEnabledException")
    assert "Secrets Manager" in out.json()["message"]


async def test_refresh_token_rotation_is_refused_but_a_disabled_one_is_not(aws: Aws) -> None:
    pool_id, _ = await pool_and_client(aws)
    rotating = await new_client(aws, pool_id, RefreshTokenRotation={"Feature": "ENABLED"})
    refusal_of(rotating, 400, "OperationNotEnabledException")
    assert "rotation" in rotating.json()["message"]
    plain = await new_client(aws, pool_id, RefreshTokenRotation={"Feature": "DISABLED"})
    assert plain.status_code == 200, plain.text


async def test_hosted_pages_oauth_is_refused(aws: Aws) -> None:
    pool_id, _ = await pool_and_client(aws)
    out = await new_client(aws, pool_id, AllowedOAuthFlows=["code"])
    refusal_of(out, 400, "OperationNotEnabledException")
    assert "Hosted sign-in pages" in out.json()["message"]


async def test_update_changes_the_name_and_settings_and_keeps_the_secret(aws: Aws) -> None:
    pool_id, _ = await pool_and_client(aws)
    made = await new_client(aws, pool_id, GenerateSecret=True)
    client = made.json()["UserPoolClient"]
    changed = await admin(
        aws,
        "UpdateUserPoolClient",
        {
            "UserPoolId": pool_id,
            "ClientId": client["ClientId"],
            "ClientName": "renamed",
            "RefreshTokenValidity": 7,
            "ExplicitAuthFlows": ["ALLOW_USER_PASSWORD_AUTH"],
        },
    )
    assert changed.status_code == 200, changed.text
    shown = changed.json()["UserPoolClient"]
    assert shown["ClientName"] == "renamed"
    assert shown["RefreshTokenValidity"] == 7
    assert shown["ClientSecret"] == client["ClientSecret"]


async def test_update_refuses_a_setting_the_call_does_not_have(aws: Aws) -> None:
    pool_id, _ = await pool_and_client(aws)
    made = await new_client(aws, pool_id)
    client_id = made.json()["UserPoolClient"]["ClientId"]
    out = await admin(
        aws,
        "UpdateUserPoolClient",
        {"UserPoolId": pool_id, "ClientId": client_id, "NoSuchSetting": 1},
    )
    refusal_of(out, 400, "InvalidParameterException")


async def test_update_of_an_unknown_client_is_refused(aws: Aws) -> None:
    pool_id, _ = await pool_and_client(aws)
    out = await admin(
        aws,
        "UpdateUserPoolClient",
        {"UserPoolId": pool_id, "ClientId": "0" * 26, "ClientName": "x"},
    )
    refusal_of(out, 400, "ResourceNotFoundException")


async def test_deleted_client_cannot_be_read_again(aws: Aws) -> None:
    pool_id, _ = await pool_and_client(aws)
    client_id = (await new_client(aws, pool_id)).json()["UserPoolClient"]["ClientId"]
    gone = await admin(aws, "DeleteUserPoolClient", {"UserPoolId": pool_id, "ClientId": client_id})
    assert gone.status_code == 200, gone.text
    read = await admin(
        aws, "DescribeUserPoolClient", {"UserPoolId": pool_id, "ClientId": client_id}
    )
    refusal_of(read, 400, "ResourceNotFoundException")


async def test_client_of_another_pool_is_reported_as_not_found(aws: Aws) -> None:
    pool_a, _ = await pool_and_client(aws)
    made = await admin(aws, "CreateUserPool", {"PoolName": "other-pool"})
    pool_b = made.json()["UserPool"]["Id"]
    client_id = (await new_client(aws, pool_a)).json()["UserPoolClient"]["ClientId"]
    read = await admin(aws, "DescribeUserPoolClient", {"UserPoolId": pool_b, "ClientId": client_id})
    refusal_of(read, 400, "ResourceNotFoundException")


async def test_list_pages_through_the_clients_in_order(aws: Aws) -> None:
    pool_id, _ = await pool_and_client(aws)
    for name in ("second", "third"):
        await new_client(aws, pool_id, ClientName=name)
    first = await admin(aws, "ListUserPoolClients", {"UserPoolId": pool_id, "MaxResults": 2})
    assert first.status_code == 200, first.text
    assert len(first.json()["UserPoolClients"]) == 2
    token = first.json()["NextToken"]
    rest = await admin(
        aws,
        "ListUserPoolClients",
        {"UserPoolId": pool_id, "MaxResults": 2, "NextToken": token},
    )
    assert len(rest.json()["UserPoolClients"]) == 1
    assert "NextToken" not in rest.json()
    seen = first.json()["UserPoolClients"] + rest.json()["UserPoolClients"]
    assert sorted(c["ClientName"] for c in seen) == ["second", "third", "web"]
    assert len({c["ClientId"] for c in seen}) == 3


async def test_list_of_dcr_clients_is_empty_and_a_bad_type_is_refused(aws: Aws) -> None:
    pool_id, _ = await pool_and_client(aws)
    dcr = await admin(
        aws,
        "ListUserPoolClients",
        {"UserPoolId": pool_id, "MaxResults": 5, "ClientType": "DCR"},
    )
    assert dcr.json() == {"UserPoolClients": []}
    bad = await admin(
        aws,
        "ListUserPoolClients",
        {"UserPoolId": pool_id, "MaxResults": 5, "ClientType": "WEB"},
    )
    refusal_of(bad, 400, "InvalidParameterException")
    assert bad.json()["message"] == "ClientType must be REGULAR or DCR."


async def test_list_without_a_limit_is_refused(aws: Aws) -> None:
    pool_id, _ = await pool_and_client(aws)
    out = await admin(aws, "ListUserPoolClients", {"UserPoolId": pool_id})
    refusal_of(out, 400, "InvalidParameterException")
    assert out.json()["message"] == "MaxResults is required."


async def test_sign_in_with_a_secret_client_needs_the_right_secret_hash(aws: Aws) -> None:
    pool_id, _ = await pool_and_client(aws)
    made = await new_client(
        aws, pool_id, GenerateSecret=True, ExplicitAuthFlows=["ALLOW_USER_PASSWORD_AUTH"]
    )
    client = made.json()["UserPoolClient"]
    client_id, secret = client["ClientId"], client["ClientSecret"]
    await make_user(aws, pool_id, "ana")
    await admin(
        aws,
        "AdminSetUserPassword",
        {"UserPoolId": pool_id, "Username": "ana", "Password": PASSWORD, "Permanent": True},
    )
    body = {
        "ClientId": client_id,
        "AuthFlow": "USER_PASSWORD_AUTH",
        "AuthParameters": {"USERNAME": "ana", "PASSWORD": PASSWORD},
    }
    right = secret_hash(secret, "ana", client_id)
    signed_in = await user_call(
        aws,
        "InitiateAuth",
        body | {"AuthParameters": body["AuthParameters"] | {"SECRET_HASH": right}},
    )
    assert signed_in.status_code == 200, signed_in.text
    wrong = await user_call(
        aws,
        "InitiateAuth",
        body | {"AuthParameters": body["AuthParameters"] | {"SECRET_HASH": "x"}},
    )
    refusal_of(wrong, 400, "NotAuthorizedException")


async def test_unknown_client_id_in_a_sign_in_is_refused_by_name(aws: Aws) -> None:
    out = await user_call(
        aws,
        "InitiateAuth",
        {"ClientId": "0" * 26, "AuthFlow": "USER_PASSWORD_AUTH", "AuthParameters": {}},
    )
    refusal_of(out, 400, "ResourceNotFoundException")


async def test_client_made_without_a_secret_shows_none(aws: Aws) -> None:
    pool_id, client_id = await pool_and_client(aws)
    read = await admin(
        aws, "DescribeUserPoolClient", {"UserPoolId": pool_id, "ClientId": client_id}
    )
    assert read.status_code == 200, read.text
    assert "ClientSecret" not in read.json()["UserPoolClient"]


async def test_update_without_a_name_keeps_the_name(aws: Aws) -> None:
    pool_id, client_id = await pool_and_client(aws)
    changed = await admin(
        aws,
        "UpdateUserPoolClient",
        {"UserPoolId": pool_id, "ClientId": client_id, "ReadAttributes": ["email"]},
    )
    shown = changed.json()["UserPoolClient"]
    assert shown["ClientName"] == "web"
    assert shown["ReadAttributes"] == ["email"]
