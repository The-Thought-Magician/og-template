"""The Amazon Cognito door over the server: what a call's body may hold, which target a call names,
and the key set address of a pool. A request that is not a Cognito call is refused in Cognito's
shape, and an identity pool call is answered by the identity table."""

import base64
import json

import httpx

from .conftest import Aws
from .test_identity_amazon_api import IDP, JSON, aws, pool_and_client  # noqa: F401

IDENTITY = "AWSCognitoIdentityService."


async def signed(aws: Aws, target: str, body: bytes) -> httpx.Response:
    headers = {"x-amz-target": target, "content-type": JSON}
    return await aws.send("POST", "/", body, headers, service="cognito-idp")


async def test_a_call_with_an_empty_body_is_read_as_no_parameters(aws: Aws) -> None:
    out = await signed(aws, IDP + "DescribeUserPool", b"")
    assert out.status_code == 400
    assert out.json()["__type"] == "InvalidParameterException"
    assert out.json()["message"] == "UserPoolId is required, as a text value."


async def test_a_body_that_is_not_json_is_refused_as_a_serialization_error(aws: Aws) -> None:
    out = await signed(aws, IDP + "ListUserPools", b"{not json")
    assert out.status_code == 400
    assert out.json()["__type"] == "SerializationException"
    assert out.json()["message"] == "The request body is not a JSON object."


async def test_a_json_body_that_is_a_list_is_refused_as_a_serialization_error(aws: Aws) -> None:
    out = await signed(aws, IDP + "ListUserPools", b"[1, 2]")
    assert out.status_code == 400
    assert out.json()["__type"] == "SerializationException"


async def test_the_refusal_names_its_request_in_the_header(aws: Aws) -> None:
    out = await signed(aws, IDP + "ListUserPools", b"[1]")
    assert out.headers["x-amzn-errortype"] == "SerializationException"
    assert out.headers["x-amzn-requestid"]


async def test_an_identity_pool_call_is_answered_by_the_identity_table(aws: Aws) -> None:
    body = json.dumps({"IdentityPoolName": "pool-of-ids", "AllowUnauthenticatedIdentities": True})
    made = await aws.send(
        "POST",
        "/",
        body.encode(),
        {"x-amz-target": IDENTITY + "CreateIdentityPool", "content-type": JSON},
        service="cognito-identity",
    )
    assert made.status_code == 200, made.text
    pool_id = made.json()["IdentityPoolId"]
    listed = await aws.send(
        "POST",
        "/",
        json.dumps({"MaxResults": 10}).encode(),
        {"x-amz-target": IDENTITY + "ListIdentityPools", "content-type": JSON},
        service="cognito-identity",
    )
    assert listed.status_code == 200, listed.text
    assert pool_id in [p["IdentityPoolId"] for p in listed.json()["IdentityPools"]]


async def test_a_get_with_a_cognito_target_but_no_key_set_address_is_refused(aws: Aws) -> None:
    out = await aws.http.get("/", headers={"x-amz-target": IDP + "ListUserPools"})
    assert out.status_code == 400
    assert out.json()["__type"] == "InvalidAction"
    assert out.json()["message"] == "This address is not a key set of this machine."


async def test_a_post_to_a_key_set_address_without_a_cognito_target_is_refused(aws: Aws) -> None:
    out = await aws.http.post("/ab_cd/.well-known/jwks.json", content=b"{}")
    assert out.status_code == 400
    assert out.json()["__type"] == "InvalidAction"
    assert out.json()["message"] == "This call is not an Amazon Cognito call."


async def test_key_set_is_served_as_json_with_an_hour_of_cache(aws: Aws) -> None:
    pool_id, _ = await pool_and_client(aws)
    keys = await aws.http.get(f"/{pool_id}/.well-known/jwks.json")
    assert keys.status_code == 200
    assert keys.headers["cache-control"] == "max-age=3600"
    assert keys.headers["content-type"].startswith("application/json")
    key = keys.json()["keys"][0]
    assert key["alg"] == "RS256" and key["use"] == "sig"
    assert len(base64.urlsafe_b64decode(key["n"] + "==")) >= 256  # a 2048-bit modulus or more


async def test_key_set_of_an_unknown_pool_is_refused(aws: Aws) -> None:
    out = await aws.http.get("/us-east-1_missing1/.well-known/jwks.json")
    assert out.status_code == 400
    assert out.json()["__type"] == "ResourceNotFoundException"
