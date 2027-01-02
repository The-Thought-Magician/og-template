"""The tokens of a Cognito user over the server: signing a user out everywhere, revoking one refresh
token, refusing a token that is forged, tampered with, from another issuer or from a pool that is
gone, the client secret that a revoke or a refresh must give, and the password reset by code for a
user who is new, forced to change, or hidden by the pool."""

import base64
import json
from typing import Any

import httpx

from .conftest import Aws
from .test_identity_amazon_api import PASSWORD, admin, aws, pool_and_client, user_call  # noqa: F401
from .test_identity_amazon_clients_cov import new_client, secret_hash
from .test_identity_amazon_users_cov import (  # noqa: F401
    FakeMail,
    hidden_client,
    mail_on,
    mailer,
    make_user,
)

FRESH = "Fresh-horse-2!"
EMAIL = "ana@example.test"


def refusal_of(out: httpx.Response, status: int, code: str) -> str:
    assert out.status_code == status, out.text
    assert out.json()["__type"] == code
    return str(out.json()["message"])


def tokens_of(out: httpx.Response) -> dict[str, Any]:
    assert out.status_code == 200, out.text
    return dict(out.json()["AuthenticationResult"])


def _b64(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


def _claims(token: str) -> dict[str, Any]:
    body = token.split(".")[1]
    return json.loads(base64.urlsafe_b64decode(body + "=" * (-len(body) % 4)))


def with_claims(claims: dict[str, Any]) -> str:
    """A token with these claims and no real signature; only the shape is right."""
    head = _b64(json.dumps({"alg": "RS256", "typ": "JWT"}).encode())
    return f"{head}.{_b64(json.dumps(claims).encode())}.{_b64(b'no-signature')}"


async def signed_in(aws: Aws, pool_id: str, client_id: str, name: str = "ana") -> dict[str, Any]:
    body = {
        "ClientId": client_id,
        "AuthFlow": "USER_PASSWORD_AUTH",
        "AuthParameters": {"USERNAME": name, "PASSWORD": PASSWORD},
    }
    return tokens_of(await user_call(aws, "InitiateAuth", body))


async def confirmed_user(aws: Aws, pool_id: str, name: str = "ana", **extra: Any) -> None:
    made = await make_user(aws, pool_id, name, **extra)
    assert made.status_code == 200, made.text
    set_it = {"UserPoolId": pool_id, "Username": name, "Password": PASSWORD, "Permanent": True}
    assert (await admin(aws, "AdminSetUserPassword", set_it)).status_code == 200


async def test_global_sign_out_ends_the_access_token_and_the_refresh_token(aws: Aws) -> None:
    pool_id, client_id = await pool_and_client(aws)
    await confirmed_user(aws, pool_id)
    first = await signed_in(aws, pool_id, client_id)
    out = await user_call(aws, "GlobalSignOut", {"AccessToken": first["AccessToken"]})
    assert out.status_code == 200, out.text
    old = await user_call(aws, "GetUser", {"AccessToken": first["AccessToken"]})
    assert refusal_of(old, 400, "NotAuthorizedException") == "Access Token has been revoked"
    again = await user_call(
        aws,
        "GetTokensFromRefreshToken",
        {"ClientId": client_id, "RefreshToken": first["RefreshToken"]},
    )
    assert refusal_of(again, 400, "NotAuthorizedException") == "Refresh Token has been revoked"


async def test_admin_sign_out_ends_the_refresh_tokens_of_the_named_user(aws: Aws) -> None:
    pool_id, client_id = await pool_and_client(aws)
    await confirmed_user(aws, pool_id)
    first = await signed_in(aws, pool_id, client_id)
    out = await admin(aws, "AdminUserGlobalSignOut", {"UserPoolId": pool_id, "Username": "ana"})
    assert out.status_code == 200, out.text
    again = await user_call(
        aws,
        "GetTokensFromRefreshToken",
        {"ClientId": client_id, "RefreshToken": first["RefreshToken"]},
    )
    refusal_of(again, 400, "NotAuthorizedException")
    unknown = await admin(
        aws, "AdminUserGlobalSignOut", {"UserPoolId": pool_id, "Username": "nobody"}
    )
    message = refusal_of(unknown, 400, "UserNotFoundException")
    assert message == "User does not exist."


async def test_id_token_is_not_taken_as_an_access_token(aws: Aws) -> None:
    pool_id, client_id = await pool_and_client(aws)
    await confirmed_user(aws, pool_id)
    first = await signed_in(aws, pool_id, client_id)
    out = await user_call(aws, "GlobalSignOut", {"AccessToken": first["IdToken"]})
    assert refusal_of(out, 400, "NotAuthorizedException") == "Invalid token."


async def test_a_tampered_token_is_refused_with_the_reason(aws: Aws) -> None:
    pool_id, client_id = await pool_and_client(aws)
    await confirmed_user(aws, pool_id)
    token = (await signed_in(aws, pool_id, client_id))["AccessToken"]
    claims = _claims(token)
    claims["username"] = "someone-else"
    head, _, sig = token.split(".")
    forged = f"{head}.{_b64(json.dumps(claims).encode())}.{sig}"
    out = await user_call(aws, "GlobalSignOut", {"AccessToken": forged})
    refusal_of(out, 400, "NotAuthorizedException")


async def test_a_token_from_outside_the_user_pools_is_refused(aws: Aws) -> None:
    outside = with_claims({"iss": "https://example.test/tokens", "token_use": "access"})
    out = await user_call(aws, "GlobalSignOut", {"AccessToken": outside})
    message = refusal_of(out, 400, "NotAuthorizedException")
    assert message == "The token was not given out by a user pool."


async def test_a_token_of_a_pool_that_is_gone_is_refused_as_invalid(aws: Aws) -> None:
    gone = with_claims(
        {
            "iss": "https://cognito-idp.us-east-1.amazonaws.com/us-east-1_gone0001",
            "token_use": "access",
        }
    )
    out = await user_call(aws, "GlobalSignOut", {"AccessToken": gone})
    assert refusal_of(out, 400, "NotAuthorizedException") == "Invalid token."


async def test_a_token_that_is_not_three_parts_is_refused(aws: Aws) -> None:
    out = await user_call(aws, "GlobalSignOut", {"AccessToken": "not-a-token"})
    refusal_of(out, 400, "NotAuthorizedException")


async def test_revoking_a_made_up_token_is_quiet_and_revoking_a_real_one_ends_it(aws: Aws) -> None:
    pool_id, client_id = await pool_and_client(aws)
    await confirmed_user(aws, pool_id)
    first = await signed_in(aws, pool_id, client_id)
    quiet = await user_call(aws, "RevokeToken", {"ClientId": client_id, "Token": "made-up-token"})
    assert quiet.status_code == 200 and quiet.json() == {}
    revoked = await user_call(
        aws, "RevokeToken", {"ClientId": client_id, "Token": first["RefreshToken"]}
    )
    assert revoked.status_code == 200, revoked.text
    again = await user_call(
        aws,
        "GetTokensFromRefreshToken",
        {"ClientId": client_id, "RefreshToken": first["RefreshToken"]},
    )
    refusal_of(again, 400, "NotAuthorizedException")


async def test_client_with_a_secret_needs_it_to_refresh_and_to_revoke(aws: Aws) -> None:
    pool_id, _ = await pool_and_client(aws)
    made = await new_client(
        aws, pool_id, GenerateSecret=True, ExplicitAuthFlows=["ALLOW_USER_PASSWORD_AUTH"]
    )
    client = made.json()["UserPoolClient"]
    client_id, secret = client["ClientId"], client["ClientSecret"]
    await confirmed_user(aws, pool_id)
    sign_in = {
        "ClientId": client_id,
        "AuthFlow": "USER_PASSWORD_AUTH",
        "AuthParameters": {
            "USERNAME": "ana",
            "PASSWORD": PASSWORD,
            "SECRET_HASH": secret_hash(secret, "ana", client_id),
        },
    }
    token = tokens_of(await user_call(aws, "InitiateAuth", sign_in))["RefreshToken"]
    bare = {"ClientId": client_id, "RefreshToken": token}
    refusal_of(
        await user_call(aws, "GetTokensFromRefreshToken", bare), 400, "NotAuthorizedException"
    )
    wrong = bare | {"ClientSecret": "x" * 30}
    refusal_of(
        await user_call(aws, "GetTokensFromRefreshToken", wrong), 400, "NotAuthorizedException"
    )
    right = bare | {"ClientSecret": secret}
    assert tokens_of(await user_call(aws, "GetTokensFromRefreshToken", right))["AccessToken"]
    no_revoke = await user_call(aws, "RevokeToken", {"ClientId": client_id, "Token": token})
    refusal_of(no_revoke, 400, "NotAuthorizedException")
    done = await user_call(
        aws, "RevokeToken", {"ClientId": client_id, "Token": token, "ClientSecret": secret}
    )
    assert done.status_code == 200, done.text


async def test_forgot_password_for_an_unknown_user_is_refused_unless_names_are_hidden(
    aws: Aws,
) -> None:
    pool_id, client_id = await pool_and_client(aws)
    out = await user_call(aws, "ForgotPassword", {"ClientId": client_id, "Username": "nobody"})
    assert refusal_of(out, 400, "UserNotFoundException") == "User does not exist."
    hiding = await hidden_client(aws, pool_id)
    blank = await user_call(aws, "ForgotPassword", {"ClientId": hiding, "Username": "nobody"})
    assert blank.status_code == 200, blank.text
    assert blank.json()["CodeDeliveryDetails"] == {
        "Destination": "",
        "DeliveryMedium": "EMAIL",
        "AttributeName": "email",
    }


async def test_forgot_password_needs_an_email_on_the_user_unless_names_are_hidden(aws: Aws) -> None:
    pool_id, client_id = await pool_and_client(aws)
    await confirmed_user(aws, pool_id)
    out = await user_call(aws, "ForgotPassword", {"ClientId": client_id, "Username": "ana"})
    message = refusal_of(out, 400, "InvalidParameterException")
    assert message == "Password reset needs a verified email on the user."
    hiding = await hidden_client(aws, pool_id)
    blank = await user_call(aws, "ForgotPassword", {"ClientId": hiding, "Username": "ana"})
    assert blank.json()["CodeDeliveryDetails"]["Destination"] == ""


async def test_reset_of_a_user_forced_to_change_makes_the_user_confirmed(
    aws: Aws, mailer: FakeMail
) -> None:
    pool_id, client_id = await pool_and_client(aws)
    await make_user(aws, pool_id, "ana", UserAttributes=[{"Name": "email", "Value": EMAIL}])
    temp = {"UserPoolId": pool_id, "Username": "ana", "Password": PASSWORD, "Permanent": False}
    assert (await admin(aws, "AdminSetUserPassword", temp)).status_code == 200
    await user_call(aws, "ForgotPassword", {"ClientId": client_id, "Username": "ana"})
    done = await user_call(
        aws,
        "ConfirmForgotPassword",
        {
            "ClientId": client_id,
            "Username": "ana",
            "ConfirmationCode": mailer.code(),
            "Password": FRESH,
        },
    )
    assert done.status_code == 200, done.text
    shown = await admin(aws, "AdminGetUser", {"UserPoolId": pool_id, "Username": "ana"})
    assert shown.json()["UserStatus"] == "CONFIRMED"
    signed = await user_call(
        aws,
        "InitiateAuth",
        {
            "ClientId": client_id,
            "AuthFlow": "USER_PASSWORD_AUTH",
            "AuthParameters": {"USERNAME": "ana", "PASSWORD": FRESH},
        },
    )
    assert signed.status_code == 200, signed.text


async def test_reset_of_a_confirmed_user_keeps_the_confirmed_status(
    aws: Aws, mailer: FakeMail
) -> None:
    pool_id, client_id = await pool_and_client(aws)
    await make_user(aws, pool_id, "ana", UserAttributes=[{"Name": "email", "Value": EMAIL}])
    set_it = {"UserPoolId": pool_id, "Username": "ana", "Password": PASSWORD, "Permanent": True}
    assert (await admin(aws, "AdminSetUserPassword", set_it)).status_code == 200
    await user_call(aws, "ForgotPassword", {"ClientId": client_id, "Username": "ana"})
    done = await user_call(
        aws,
        "ConfirmForgotPassword",
        {
            "ClientId": client_id,
            "Username": "ana",
            "ConfirmationCode": mailer.code(),
            "Password": FRESH,
        },
    )
    assert done.status_code == 200, done.text
    shown = await admin(aws, "AdminGetUser", {"UserPoolId": pool_id, "Username": "ana"})
    assert shown.json()["UserStatus"] == "CONFIRMED"


async def test_reset_to_a_weak_password_is_refused_and_the_old_one_still_works(
    aws: Aws, mailer: FakeMail
) -> None:
    pool_id, client_id = await pool_and_client(aws)
    await make_user(aws, pool_id, "ana", UserAttributes=[{"Name": "email", "Value": EMAIL}])
    set_it = {"UserPoolId": pool_id, "Username": "ana", "Password": PASSWORD, "Permanent": True}
    assert (await admin(aws, "AdminSetUserPassword", set_it)).status_code == 200
    await user_call(aws, "ForgotPassword", {"ClientId": client_id, "Username": "ana"})
    weak = await user_call(
        aws,
        "ConfirmForgotPassword",
        {
            "ClientId": client_id,
            "Username": "ana",
            "ConfirmationCode": mailer.code(),
            "Password": "weakpass",
        },
    )
    refusal_of(weak, 400, "InvalidPasswordException")
    signed = await user_call(
        aws,
        "InitiateAuth",
        {
            "ClientId": client_id,
            "AuthFlow": "USER_PASSWORD_AUTH",
            "AuthParameters": {"USERNAME": "ana", "PASSWORD": PASSWORD},
        },
    )
    assert signed.status_code == 200, signed.text


async def test_confirm_reset_for_an_unknown_user_is_named_or_hidden(aws: Aws) -> None:
    pool_id, client_id = await pool_and_client(aws)
    body = {"Username": "nobody", "ConfirmationCode": "123456", "Password": FRESH}
    out = await user_call(aws, "ConfirmForgotPassword", {"ClientId": client_id} | body)
    assert refusal_of(out, 400, "UserNotFoundException") == "User does not exist."
    hiding = await hidden_client(aws, pool_id)
    quiet = await user_call(aws, "ConfirmForgotPassword", {"ClientId": hiding} | body)
    message = refusal_of(quiet, 400, "CodeMismatchException")
    assert message == "Invalid verification code provided, try again."
