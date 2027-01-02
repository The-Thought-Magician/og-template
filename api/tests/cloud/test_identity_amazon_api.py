"""The Amazon Cognito calls over the server, with the `aws` fixture of tests/cloud/conftest.py.

Admin calls are signed with the test key; the user's calls carry their own token or client and
are not signed, as Cognito's own are. Nothing here calls a real cloud, and no mail is sent: mail
is off in these tests, so the calls that need a code are refused with a plain sentence.
"""

import json
from collections.abc import AsyncIterator
from typing import Any

import httpx
import pytest
from fastapi import FastAPI

from app.cloud.auth import add_key

from .conftest import SECRET, Aws

JSON = "application/x-amz-json-1.1"
IDP = "AWSCognitoIdentityProviderService."
PASSWORD = "Correct-horse-1!"


@pytest.fixture
async def aws(cloud: FastAPI) -> AsyncIterator[Aws]:
    # The identity calls need a key whose identity prefix allows these pool names; "" is any.
    async with cloud.state.sessions.begin() as session:
        await add_key(
            session, SECRET, None, None, "identity-key", "identity-key-secret", identity_prefix=""
        )
    transport = httpx.ASGITransport(cloud)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as http:
        yield Aws(http, "identity-key", "identity-key-secret")


async def admin(aws: Aws, op: str, body: dict[str, Any]) -> httpx.Response:
    headers = {"x-amz-target": IDP + op, "content-type": JSON}
    return await aws.send("POST", "/", json.dumps(body).encode(), headers, service="cognito-idp")


async def user_call(aws: Aws, op: str, body: dict[str, Any]) -> httpx.Response:
    headers = {"x-amz-target": IDP + op, "content-type": JSON}
    return await aws.http.post("/", content=json.dumps(body).encode(), headers=headers)


async def pool_and_client(aws: Aws) -> tuple[str, str]:
    made = await admin(aws, "CreateUserPool", {"PoolName": "app-users"})
    assert made.status_code == 200, made.text
    pool_id = made.json()["UserPool"]["Id"]
    client = await admin(
        aws,
        "CreateUserPoolClient",
        {
            "UserPoolId": pool_id,
            "ClientName": "web",
            "ExplicitAuthFlows": ["ALLOW_USER_PASSWORD_AUTH"],
        },
    )
    assert client.status_code == 200, client.text
    return pool_id, client.json()["UserPoolClient"]["ClientId"]


async def test_pool_is_made_and_read_back(aws: Aws) -> None:
    pool_id, _ = await pool_and_client(aws)
    read = await admin(aws, "DescribeUserPool", {"UserPoolId": pool_id})
    assert read.status_code == 200
    assert read.json()["UserPool"]["Name"] == "app-users"
    assert read.json()["UserPool"]["Arn"].endswith(f"userpool/{pool_id}")


async def test_unknown_operation_is_refused_with_the_cloud_error_shape(aws: Aws) -> None:
    out = await user_call(aws, "GetIdentityProviderByIdentifier", {})
    assert out.status_code == 400
    assert out.json()["__type"] == "OperationNotEnabledException"
    assert "message" in out.json()
    assert out.headers["x-amzn-errortype"] == "OperationNotEnabledException"


async def test_srp_flow_is_refused_at_the_client(aws: Aws) -> None:
    made = await admin(aws, "CreateUserPool", {"PoolName": "srp-pool"})
    pool_id = made.json()["UserPool"]["Id"]
    refused = await admin(
        aws,
        "CreateUserPoolClient",
        {"UserPoolId": pool_id, "ClientName": "x", "ExplicitAuthFlows": ["ALLOW_USER_SRP_AUTH"]},
    )
    assert refused.status_code == 400
    assert refused.json()["__type"] == "OperationNotEnabledException"


async def test_lambda_triggers_are_refused_at_creation(aws: Aws) -> None:
    out = await admin(
        aws,
        "CreateUserPool",
        {"PoolName": "hooks", "LambdaConfig": {"PreSignUp": "arn:aws:lambda:x"}},
    )
    assert out.status_code == 400
    assert out.json()["__type"] == "InvalidParameterException"


async def test_sign_up_is_refused_while_mail_is_off(aws: Aws) -> None:
    _, client_id = await pool_and_client(aws)
    out = await user_call(
        aws,
        "SignUp",
        {
            "ClientId": client_id,
            "Username": "ana",
            "Password": PASSWORD,
            "UserAttributes": [{"Name": "email", "Value": "ana@example.com"}],
        },
    )
    assert out.status_code == 400
    assert out.json()["__type"] == "CodeDeliveryFailureException"


async def test_admin_user_signs_in_with_a_password_and_gets_tokens(aws: Aws) -> None:
    pool_id, client_id = await pool_and_client(aws)
    made = await admin(
        aws,
        "AdminCreateUser",
        {"UserPoolId": pool_id, "Username": "ana", "MessageAction": "SUPPRESS"},
    )
    assert made.status_code == 200, made.text
    set_password = await admin(
        aws,
        "AdminSetUserPassword",
        {"UserPoolId": pool_id, "Username": "ana", "Password": PASSWORD, "Permanent": True},
    )
    assert set_password.status_code == 200, set_password.text
    signed_in = await user_call(
        aws,
        "InitiateAuth",
        {
            "ClientId": client_id,
            "AuthFlow": "USER_PASSWORD_AUTH",
            "AuthParameters": {"USERNAME": "ana", "PASSWORD": PASSWORD},
        },
    )
    assert signed_in.status_code == 200, signed_in.text
    result = signed_in.json()["AuthenticationResult"]
    assert result["TokenType"] == "Bearer" and result["RefreshToken"]
    me = await user_call(aws, "GetUser", {"AccessToken": result["AccessToken"]})
    assert me.status_code == 200
    assert me.json()["Username"] == "ana"


async def test_wrong_passwords_lock_the_user_and_answer_the_same(aws: Aws) -> None:
    pool_id, client_id = await pool_and_client(aws)
    made = {"UserPoolId": pool_id, "Username": "bo", "MessageAction": "SUPPRESS"}
    await admin(aws, "AdminCreateUser", made)
    await admin(
        aws,
        "AdminSetUserPassword",
        {"UserPoolId": pool_id, "Username": "bo", "Password": PASSWORD, "Permanent": True},
    )
    body = {
        "ClientId": client_id,
        "AuthFlow": "USER_PASSWORD_AUTH",
        "AuthParameters": {"USERNAME": "bo", "PASSWORD": "Wrong-guess-1!"},
    }
    for _ in range(5):
        wrong = await user_call(aws, "InitiateAuth", body)
        assert wrong.json()["__type"] == "NotAuthorizedException"
    right = {"USERNAME": "bo", "PASSWORD": PASSWORD}
    locked = await user_call(aws, "InitiateAuth", body | {"AuthParameters": right})
    assert locked.status_code == 400
    assert locked.json()["__type"] == "NotAuthorizedException"
    assert locked.json()["message"] == "Incorrect username or password."


async def test_key_set_serves_the_pool_public_key(aws: Aws) -> None:
    pool_id, _ = await pool_and_client(aws)
    keys = await aws.http.get(f"/{pool_id}/.well-known/jwks.json")
    assert keys.status_code == 200
    assert keys.json()["keys"][0]["kty"] == "RSA"
    assert "d" not in keys.json()["keys"][0]


async def test_list_user_pools_needs_max_results(aws: Aws) -> None:
    out = await admin(aws, "ListUserPools", {})
    assert out.status_code == 400
    assert out.json()["__type"] == "InvalidParameterException"
