"""The software token (authenticator app) of a Cognito user over the server: a code is proved
before it is on, the sign-in asks for it only while it is on, and it can be switched off and on
again by the user or by an admin. Each test says what must hold and checks the names the cloud
would give."""

import httpx

from .conftest import Aws
from .test_identity_amazon_api import admin, aws, pool_and_client, user_call  # noqa: F401
from .test_identity_amazon_signin_cov import (
    code_for,
    confirmed_user,
    enable_totp,
    seed_of,
    start,
    tokens_of,
)


def refusal_of(out: httpx.Response, status: int, code: str) -> str:
    assert out.status_code == status, out.text
    assert out.json()["__type"] == code
    return str(out.json()["message"])


async def user_with_token(aws: Aws) -> tuple[str, str]:
    """A confirmed user who has signed in, as (client id, access token)."""
    pool_id, client_id = await pool_and_client(aws)
    await confirmed_user(aws, pool_id, "ana")
    return client_id, tokens_of(await start(aws, client_id, "ana"))["AccessToken"]


async def preference(aws: Aws, access: str, enabled: object) -> httpx.Response:
    body = {"AccessToken": access, "SoftwareTokenMfaSettings": {"Enabled": enabled}}
    return await user_call(aws, "SetUserMFAPreference", body)


async def test_a_code_cannot_be_proved_before_a_seed_is_made(aws: Aws) -> None:
    _, access = await user_with_token(aws)
    out = await user_call(aws, "VerifySoftwareToken", {"AccessToken": access, "UserCode": "123456"})
    message = refusal_of(out, 400, "SoftwareTokenMFANotFoundException")
    assert message == "Software token MFA is not set up."


async def test_the_code_preference_needs_a_true_or_false_flag(aws: Aws) -> None:
    _, access = await user_with_token(aws)
    out = await preference(aws, access, "yes")
    message = refusal_of(out, 400, "InvalidParameterException")
    assert message == "SoftwareTokenMfaSettings needs a true or false Enabled."


async def test_the_code_cannot_be_turned_on_before_the_first_code_is_proved(aws: Aws) -> None:
    _, access = await user_with_token(aws)
    made = await user_call(aws, "AssociateSoftwareToken", {"AccessToken": access})
    assert made.status_code == 200, made.text
    out = await preference(aws, access, True)
    message = refusal_of(out, 400, "MFAMethodNotFoundException")
    assert message == "Software token MFA is not set up yet."


async def test_a_user_who_turns_the_code_off_signs_in_without_being_asked(aws: Aws) -> None:
    client_id, access = await user_with_token(aws)
    await enable_totp(aws, client_id)
    asked = await start(aws, client_id, "ana")
    assert asked.json()["ChallengeName"] == "SOFTWARE_TOKEN_MFA"
    off = await preference(aws, access, False)
    assert off.status_code == 200, off.text
    assert "AuthenticationResult" in (await start(aws, client_id, "ana")).json()


async def test_turning_the_code_back_on_makes_sign_in_ask_for_it_again(aws: Aws) -> None:
    client_id, access = await user_with_token(aws)
    await enable_totp(aws, client_id)
    assert (await preference(aws, access, False)).status_code == 200
    assert "AuthenticationResult" in (await start(aws, client_id, "ana")).json()
    assert (await preference(aws, access, True)).status_code == 200
    asked_again = await start(aws, client_id, "ana")
    assert asked_again.json()["ChallengeName"] == "SOFTWARE_TOKEN_MFA"


async def test_an_admin_can_switch_the_code_off_for_a_user(aws: Aws) -> None:
    pool_id, client_id = await pool_and_client(aws)
    await confirmed_user(aws, pool_id, "ana")
    access = tokens_of(await start(aws, client_id, "ana"))["AccessToken"]
    made = await user_call(aws, "AssociateSoftwareToken", {"AccessToken": access})
    seed = seed_of(made.json()["SecretCode"])
    proved = await user_call(
        aws, "VerifySoftwareToken", {"AccessToken": access, "UserCode": code_for(seed)}
    )
    assert proved.json() == {"Status": "SUCCESS"}
    body = {
        "UserPoolId": pool_id,
        "Username": "ana",
        "SoftwareTokenMfaSettings": {"Enabled": False},
    }
    switched = await admin(aws, "AdminSetUserMFAPreference", body)
    assert switched.status_code == 200, switched.text
    assert "AuthenticationResult" in (await start(aws, client_id, "ana")).json()
