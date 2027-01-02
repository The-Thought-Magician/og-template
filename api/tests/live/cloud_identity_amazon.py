# The cloud's client is not in the project, so its imports are not checked.
# pyright: reportMissingImports=false, reportMissingModuleSource=false
# The SDK is not installed here, so its objects have no type.
# pyright: reportAttributeAccessIssue=false, reportIndexIssue=false
"""Runs the official AWS SDK for Python (boto3) Cognito clients against a running server.

It prints each check that passed. It is not part of the test run. Set these first, with the values
`key add --cloud amazon --identity ""` printed:

    COGNITO_URL              the server address, for example http://127.0.0.1:8200
    AWS_ACCESS_KEY_ID        the key the server printed
    AWS_SECRET_ACCESS_KEY    its secret
    AWS_REGION               optional, the region the server signs for (us-east-1 by default)

Then run:
    uv run --with boto3 python tests/live/cloud_identity_amazon.py
It makes and deletes its own user pool, whose name starts with "live-". The key must have identity
prefix "" (every name) or a prefix that "live-" starts with. Mail is off on the server, so the
checks use AdminCreateUser with MessageAction SUPPRESS and never a code.
"""

import os
import sys
import uuid
from collections.abc import Callable

import boto3
from botocore.exceptions import ClientError

PASSED: list[str] = []


def check(name: str, run: Callable[[], object]) -> object:
    result = run()
    PASSED.append(name)
    print(f"ok  {name}")
    return result


def main() -> int:
    url = os.environ["COGNITO_URL"]
    region = os.environ.get("AWS_REGION", "us-east-1")
    cognito = boto3.client("cognito-idp", endpoint_url=url, region_name=region)
    identity = boto3.client("cognito-identity", endpoint_url=url, region_name=region)
    name = f"live-{uuid.uuid4().hex[:8]}"
    pool_id = check(
        "CreateUserPool",
        lambda: cognito.create_user_pool(PoolName=name)["UserPool"]["Id"],
    )
    client_id = check(
        "CreateUserPoolClient",
        lambda: cognito.create_user_pool_client(
            UserPoolId=pool_id,
            ClientName="web",
            ExplicitAuthFlows=["ALLOW_USER_PASSWORD_AUTH", "ALLOW_REFRESH_TOKEN_AUTH"],
        )["UserPoolClient"]["ClientId"],
    )
    check(
        "AdminCreateUser",
        lambda: cognito.admin_create_user(
            UserPoolId=pool_id,
            Username="ana",
            MessageAction="SUPPRESS",
            TemporaryPassword="Temp-pass-1!",
        ),
    )
    check(
        "AdminSetUserPassword",
        lambda: cognito.admin_set_user_password(
            UserPoolId=pool_id, Username="ana", Password="Correct-horse-1!", Permanent=True
        ),
    )
    tokens = check(
        "InitiateAuth",
        lambda: cognito.initiate_auth(
            ClientId=client_id,
            AuthFlow="USER_PASSWORD_AUTH",
            AuthParameters={"USERNAME": "ana", "PASSWORD": "Correct-horse-1!"},
        )["AuthenticationResult"],
    )
    check("GetUser", lambda: cognito.get_user(AccessToken=tokens["AccessToken"]))
    check(
        "GetTokensFromRefreshToken",
        lambda: cognito.initiate_auth(
            ClientId=client_id,
            AuthFlow="REFRESH_TOKEN_AUTH",
            AuthParameters={"REFRESH_TOKEN": tokens["RefreshToken"]},
        ),
    )
    try:
        cognito.initiate_auth(
            ClientId=client_id,
            AuthFlow="USER_PASSWORD_AUTH",
            AuthParameters={"USERNAME": "ana", "PASSWORD": "Wrong-guess-1!"},
        )
        print("FAIL wrong password was accepted")
        return 1
    except ClientError as error:
        assert error.response["Error"]["Code"] == "NotAuthorizedException"
        PASSED.append("wrong password refused")
        print("ok  wrong password refused")
    check("identity pools", lambda: identity.list_identity_pools(MaxResults=5))
    check(
        "DeleteUserPool",
        lambda: cognito.delete_user_pool(UserPoolId=pool_id),
    )
    print(f"{len(PASSED)} checks passed")
    return 0


if __name__ == "__main__":
    sys.exit(main())
