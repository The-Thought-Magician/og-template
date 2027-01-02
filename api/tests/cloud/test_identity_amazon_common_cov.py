"""The helpers the Cognito handlers share, over the server: a parameter of the wrong type is refused
in one sentence by each call that reads it, a pool or a client that is not there is reported as
missing, a key sees only its own pools, a page token that is not ours is refused, and a new
identity gets a Cognito id."""

import json
from types import SimpleNamespace
from typing import cast

import httpx
import pytest
from fastapi import FastAPI

from app.cloud.auth import add_key
from app.cloud.call import Call
from app.cloud.identity.amazon_common import keep_failure, owned

from .conftest import SECRET, Aws
from .test_identity_amazon_api import admin, aws, pool_and_client, user_call  # noqa: F401
from .test_identity_amazon_users_cov import make_user


def refusal_of(out: httpx.Response, status: int, code: str) -> str:
    assert out.status_code == status, out.text
    assert out.json()["__type"] == code
    return str(out.json()["message"])


async def test_a_required_text_value_that_is_empty_is_refused(aws: Aws) -> None:
    pool_id, _ = await pool_and_client(aws)
    out = await admin(aws, "CreateUserPoolClient", {"UserPoolId": pool_id, "ClientName": ""})
    message = refusal_of(out, 400, "InvalidParameterException")
    assert message == "ClientName is required, as a text value."


async def test_an_optional_text_value_of_another_type_is_refused(aws: Aws) -> None:
    pool_id, _ = await pool_and_client(aws)
    out = await admin(
        aws,
        "CreateUserPoolClient",
        {"UserPoolId": pool_id, "ClientName": "svc", "ClientSecret": 5},
    )
    assert refusal_of(out, 400, "InvalidParameterException") == "ClientSecret must be text."


async def test_a_page_size_out_of_range_or_not_a_number_is_refused(aws: Aws) -> None:
    pool_id, _ = await pool_and_client(aws)
    for bad in ("3", True, 0, 61):
        out = await admin(aws, "ListUserPoolClients", {"UserPoolId": pool_id, "MaxResults": bad})
        message = refusal_of(out, 400, "InvalidParameterException")
        assert message == "MaxResults must be a whole number from 1 to 60."


async def test_sign_in_parameters_must_map_text_to_text(aws: Aws) -> None:
    _, client_id = await pool_and_client(aws)
    out = await user_call(
        aws,
        "InitiateAuth",
        {"ClientId": client_id, "AuthFlow": "USER_PASSWORD_AUTH", "AuthParameters": ["x"]},
    )
    message = refusal_of(out, 400, "InvalidParameterException")
    assert message == "AuthParameters must map text to text."


async def test_user_attributes_must_be_a_list(aws: Aws) -> None:
    pool_id, _ = await pool_and_client(aws)
    await make_user(aws, pool_id, "ana")
    out = await admin(
        aws,
        "AdminUpdateUserAttributes",
        {"UserPoolId": pool_id, "Username": "ana", "UserAttributes": "email"},
    )
    assert refusal_of(out, 400, "InvalidParameterException") == "UserAttributes must be a list."


@pytest.mark.parametrize(
    ("attributes", "message"),
    [
        (["email"], "UserAttributes must be a list of Name and Value pairs."),
        (
            [{"Name": "", "Value": "x"}],
            "UserAttributes needs a Name and a text Value for each attribute.",
        ),
        (
            [{"Name": "nickname", "Value": 4}],
            "UserAttributes needs a Name and a text Value for each attribute.",
        ),
        (
            [{"Name": "nickname", "Value": "a"}, {"Name": "nickname", "Value": "b"}],
            "The attribute nickname is given twice.",
        ),
    ],
)
async def test_attribute_pairs_are_checked_one_by_one(
    aws: Aws, attributes: list[object], message: str
) -> None:
    pool_id, _ = await pool_and_client(aws)
    await make_user(aws, pool_id, "ana")
    out = await admin(
        aws,
        "AdminUpdateUserAttributes",
        {"UserPoolId": pool_id, "Username": "ana", "UserAttributes": attributes},
    )
    assert refusal_of(out, 400, "InvalidParameterException") == message


async def test_a_pool_that_is_not_there_is_reported_as_missing(aws: Aws) -> None:
    out = await admin(aws, "DescribeUserPool", {"UserPoolId": "us-east-1_missing1"})
    message = refusal_of(out, 400, "ResourceNotFoundException")
    assert message == "User pool us-east-1_missing1 does not exist."


async def test_a_pool_made_by_another_key_is_reported_as_missing(aws: Aws, cloud: FastAPI) -> None:
    pool_id, _ = await pool_and_client(aws)
    async with cloud.state.sessions.begin() as session:
        await add_key(
            session, SECRET, None, None, "other-key", "other-key-secret", identity_prefix=""
        )
    other = Aws(aws.http, "other-key", "other-key-secret")
    out = await admin(other, "DescribeUserPool", {"UserPoolId": pool_id})
    refusal_of(out, 400, "ResourceNotFoundException")


async def test_a_key_with_another_name_prefix_cannot_see_a_pool(aws: Aws, cloud: FastAPI) -> None:
    async with cloud.state.sessions.begin() as session:
        await add_key(
            session, SECRET, None, None, "app-key", "app-key-secret", identity_prefix="app-"
        )
    app_key = Aws(aws.http, "app-key", "app-key-secret")
    made = await admin(aws, "CreateUserPool", {"PoolName": "ledger"})
    pool_id = made.json()["UserPool"]["Id"]
    out = await admin(app_key, "DescribeUserPool", {"UserPoolId": pool_id})
    refusal_of(out, 400, "ResourceNotFoundException")


async def test_a_client_of_another_pool_or_none_is_reported_as_missing(aws: Aws) -> None:
    pool_id, client_id = await pool_and_client(aws)
    made = await admin(aws, "CreateUserPool", {"PoolName": "other-pool"})
    other_pool = made.json()["UserPool"]["Id"]
    wrong_pool = await admin(
        aws, "DescribeUserPoolClient", {"UserPoolId": other_pool, "ClientId": client_id}
    )
    message = refusal_of(wrong_pool, 400, "ResourceNotFoundException")
    assert message == f"User pool client {client_id} does not exist."
    unknown = await admin(
        aws, "DescribeUserPoolClient", {"UserPoolId": pool_id, "ClientId": "0" * 26}
    )
    refusal_of(unknown, 400, "ResourceNotFoundException")


async def test_a_page_token_that_is_not_ours_is_refused(aws: Aws) -> None:
    pool_id, _ = await pool_and_client(aws)
    out = await admin(
        aws,
        "ListUsers",
        {"UserPoolId": pool_id, "Limit": 5, "PaginationToken": "garbage"},
    )
    assert refusal_of(out, 400, "InvalidParameterException") == "NextToken is not valid."


async def test_a_page_token_from_another_list_is_refused(aws: Aws) -> None:
    pool_id, _ = await pool_and_client(aws)
    for name in ("ana", "bo", "cy"):
        await make_user(aws, pool_id, name)
    first = await admin(aws, "ListUsers", {"UserPoolId": pool_id, "Limit": 1})
    token = first.json()["PaginationToken"]
    out = await admin(
        aws,
        "ListUserPoolClients",
        {"UserPoolId": pool_id, "MaxResults": 1, "NextToken": token},
    )
    assert refusal_of(out, 400, "InvalidParameterException") == (
        "NextToken is not valid for this list."
    )


async def test_identity_ids_have_the_region_and_an_id(aws: Aws) -> None:
    made = await aws.send(
        "POST",
        "/",
        json.dumps({"IdentityPoolName": "guests", "AllowUnauthenticatedIdentities": True}).encode(),
        {
            "x-amz-target": "AWSCognitoIdentityService.CreateIdentityPool",
            "content-type": "application/x-amz-json-1.1",
        },
        service="cognito-identity",
    )
    assert made.status_code == 200, made.text
    pool_id = made.json()["IdentityPoolId"]
    got = await aws.http.post(
        "/",
        content=json.dumps({"IdentityPoolId": pool_id}).encode(),
        headers={
            "x-amz-target": "AWSCognitoIdentityService.GetId",
            "content-type": "application/x-amz-json-1.1",
        },
    )
    assert got.status_code == 200, got.text
    identity = got.json()["IdentityId"]
    assert identity.startswith(pool_id.split(":")[0] + ":")
    assert len(identity.split(":", 1)[1]) == 36


async def test_keep_failure_needs_the_sessions_of_the_server() -> None:
    call = cast(Call, SimpleNamespace(sessions=None))

    async def nothing(_: object) -> None:
        return None

    with pytest.raises(ValueError, match="must pass sessions"):
        await keep_failure(call, nothing)


async def test_attributes_to_get_must_be_a_list_of_text(aws: Aws) -> None:
    pool_id, _ = await pool_and_client(aws)
    out = await admin(
        aws,
        "ListUsers",
        {"UserPoolId": pool_id, "Limit": 5, "AttributesToGet": [1]},
    )
    message = refusal_of(out, 400, "InvalidParameterException")
    assert message == "AttributesToGet must be a list of text."


def test_an_unsigned_call_is_not_checked_for_ownership() -> None:
    # Only a signed admin call names a key; with none, nothing is refused here.
    assert owned(None, "some-key", "ledger", "User pool us-east-1_x") is None
