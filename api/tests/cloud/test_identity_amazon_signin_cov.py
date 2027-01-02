"""The sign-in of a Cognito user over the server: the password flow and the refusals it gives, the
challenges that follow it (a new password, the set-up of an authenticator, a code from it), the
flows a client may use, and the refresh of tokens. Each test says what must hold, and checks the
tokens, the challenge names and the refusal names that the cloud would give."""

import base64
from collections.abc import Awaitable
from datetime import UTC, datetime
from typing import Any

import httpx
from fastapi import FastAPI
from sqlalchemy import update

from app.cloud.identity import amazon_mfa as mfa
from app.cloud.identity.tables_amazon import CognitoSession

from .conftest import Aws
from .test_identity_amazon_api import PASSWORD, admin, aws, pool_and_client, user_call  # noqa: F401
from .test_identity_amazon_users_cov import hidden_client, make_user

FRESH = "Fresh-horse-2!"
WRONG = "000000"


def refusal_of(out: httpx.Response, status: int, code: str) -> str:
    assert out.status_code == status, out.text
    assert out.json()["__type"] == code
    return str(out.json()["message"])


def tokens_of(out: httpx.Response) -> dict[str, Any]:
    assert out.status_code == 200, out.text
    return dict(out.json()["AuthenticationResult"])


async def pool_with(
    aws: Aws, config: dict[str, Any], flows: list[str], name: str
) -> tuple[str, str]:
    made = await admin(aws, "CreateUserPool", {"PoolName": name} | config)
    assert made.status_code == 200, made.text
    pool_id = made.json()["UserPool"]["Id"]
    client = {"UserPoolId": pool_id, "ClientName": "web", "ExplicitAuthFlows": flows}
    out = await admin(aws, "CreateUserPoolClient", client)
    assert out.status_code == 200, out.text
    return pool_id, out.json()["UserPoolClient"]["ClientId"]


async def confirmed_user(aws: Aws, pool_id: str, name: str = "ana") -> None:
    made = await make_user(aws, pool_id, name)
    assert made.status_code == 200, made.text
    set_it = {"UserPoolId": pool_id, "Username": name, "Password": PASSWORD, "Permanent": True}
    assert (await admin(aws, "AdminSetUserPassword", set_it)).status_code == 200


async def start(aws: Aws, client_id: str, name: str, password: str = PASSWORD) -> httpx.Response:
    body = {
        "ClientId": client_id,
        "AuthFlow": "USER_PASSWORD_AUTH",
        "AuthParameters": {"USERNAME": name, "PASSWORD": password},
    }
    return await user_call(aws, "InitiateAuth", body)


def seed_of(secret_code: str) -> bytes:
    return base64.b32decode(secret_code + "=" * (-len(secret_code) % 8))


def code_for(seed: bytes, ahead: int = 0) -> str:
    """The code of the step `ahead` steps from now; the server allows one step either side."""
    return mfa.code_at(seed, mfa.step_of(datetime.now(UTC)) + ahead)


async def enable_totp(aws: Aws, client_id: str, name: str = "ana") -> bytes:
    """Signs in, sets up a code from an authenticator app, and proves the first code."""
    access = tokens_of(await start(aws, client_id, name))["AccessToken"]
    made = await user_call(aws, "AssociateSoftwareToken", {"AccessToken": access})
    assert made.status_code == 200, made.text
    seed = seed_of(made.json()["SecretCode"])
    proved = await user_call(
        aws, "VerifySoftwareToken", {"AccessToken": access, "UserCode": code_for(seed)}
    )
    assert proved.json() == {"Status": "SUCCESS"}
    return seed


def answer(session: str, name: str, extra: dict[str, str] | None = None) -> dict[str, Any]:
    responses = {"USERNAME": name} | (extra or {})
    return {
        "ChallengeName": "NEW_PASSWORD_REQUIRED",
        "Session": session,
        "ChallengeResponses": responses,
    }


async def test_right_password_gets_tokens_with_a_refresh_token(aws: Aws) -> None:
    pool_id, client_id = await pool_and_client(aws)
    await confirmed_user(aws, pool_id)
    result = tokens_of(await start(aws, client_id, "ana"))
    assert result["TokenType"] == "Bearer"
    assert result["ExpiresIn"] == 3600
    assert result["RefreshToken"] and result["IdToken"]


async def test_unknown_user_is_named_as_missing_on_an_open_client(aws: Aws) -> None:
    _, client_id = await pool_and_client(aws)
    out = await start(aws, client_id, "nobody")
    assert refusal_of(out, 400, "UserNotFoundException") == "User does not exist."


async def test_unknown_user_gets_the_same_refusal_as_a_wrong_password_on_a_hiding_client(
    aws: Aws,
) -> None:
    pool_id, _ = await pool_and_client(aws)
    hiding = await hidden_client(aws, pool_id)
    out = await start(aws, hiding, "nobody")
    assert refusal_of(out, 400, "NotAuthorizedException") == "Incorrect username or password."


async def test_disabled_user_is_refused_even_with_the_right_password(aws: Aws) -> None:
    pool_id, client_id = await pool_and_client(aws)
    await confirmed_user(aws, pool_id)
    disabled = await admin(aws, "AdminDisableUser", {"UserPoolId": pool_id, "Username": "ana"})
    assert disabled.status_code == 200, disabled.text
    out = await start(aws, client_id, "ana")
    assert refusal_of(out, 400, "NotAuthorizedException") == "User is disabled."


async def test_user_who_has_not_confirmed_is_told_so(aws: Aws) -> None:
    _, client_id = await pool_and_client(aws)
    signed_up = await user_call(
        aws,
        "SignUp",
        {"ClientId": client_id, "Username": "ana", "Password": PASSWORD},
    )
    assert signed_up.status_code == 200, signed_up.text
    out = await start(aws, client_id, "ana")
    assert refusal_of(out, 400, "UserNotConfirmedException") == "User is not confirmed."


async def test_sign_in_by_email_finds_the_user_whatever_the_case(aws: Aws) -> None:
    pool_id, client_id = await pool_with(
        aws, {"UsernameAttributes": ["email"]}, ["ALLOW_USER_PASSWORD_AUTH"], "mail-pool"
    )
    mail = "ana@example.test"
    made = await make_user(aws, pool_id, mail, UserAttributes=[{"Name": "email", "Value": mail}])
    assert made.status_code == 200, made.text
    set_it = {"UserPoolId": pool_id, "Username": mail, "Password": PASSWORD, "Permanent": True}
    assert (await admin(aws, "AdminSetUserPassword", set_it)).status_code == 200
    result = tokens_of(await start(aws, client_id, "ANA@example.test"))
    assert result["AccessToken"]


async def test_a_sign_in_after_wrong_tries_clears_them(aws: Aws) -> None:
    pool_id, client_id = await pool_and_client(aws)
    await confirmed_user(aws, pool_id)
    for _ in range(2):
        refusal_of(
            await start(aws, client_id, "ana", "Wrong-guess-1!"), 400, "NotAuthorizedException"
        )
    tokens_of(await start(aws, client_id, "ana"))
    # Four more wrong tries stay under the limit of five, because the good sign-in cleared them.
    for _ in range(4):
        refusal_of(
            await start(aws, client_id, "ana", "Wrong-guess-1!"), 400, "NotAuthorizedException"
        )
    tokens_of(await start(aws, client_id, "ana"))


async def test_flow_sent_to_the_admin_call_only_is_refused_here(aws: Aws) -> None:
    _, client_id = await pool_and_client(aws)
    out = await user_call(
        aws,
        "InitiateAuth",
        {"ClientId": client_id, "AuthFlow": "ADMIN_USER_PASSWORD_AUTH", "AuthParameters": {}},
    )
    message = refusal_of(out, 400, "InvalidParameterException")
    assert message == "ADMIN_USER_PASSWORD_AUTH is sent with AdminInitiateAuth."


async def test_password_flow_the_client_does_not_enable_is_refused(aws: Aws) -> None:
    _, client_id = await pool_with(aws, {}, ["ALLOW_REFRESH_TOKEN_AUTH"], "refresh-only")
    out = await user_call(
        aws,
        "InitiateAuth",
        {"ClientId": client_id, "AuthFlow": "USER_PASSWORD_AUTH", "AuthParameters": {}},
    )
    message = refusal_of(out, 400, "InvalidParameterException")
    assert message == ("Initiation of auth flow USER_PASSWORD_AUTH is not enabled for this client.")


async def test_refresh_flow_needs_the_client_to_enable_it(aws: Aws) -> None:
    _, client_id = await pool_and_client(aws)
    out = await user_call(
        aws,
        "InitiateAuth",
        {"ClientId": client_id, "AuthFlow": "REFRESH_TOKEN_AUTH", "AuthParameters": {}},
    )
    message = refusal_of(out, 400, "InvalidParameterException")
    assert message == "Refresh sign-in is not enabled for this client."


async def test_srp_and_unknown_flows_are_refused(aws: Aws) -> None:
    _, client_id = await pool_and_client(aws)
    srp = await user_call(aws, "InitiateAuth", {"ClientId": client_id, "AuthFlow": "USER_SRP_AUTH"})
    refusal_of(srp, 400, "OperationNotEnabledException")
    plain = await user_call(aws, "InitiateAuth", {"ClientId": client_id, "AuthFlow": "PLAIN"})
    assert refusal_of(plain, 400, "InvalidParameterException") == "PLAIN is not an auth flow."


async def test_refresh_token_from_the_sign_in_gives_new_access_tokens_without_a_new_refresh(
    aws: Aws,
) -> None:
    pool_id, client_id = await pool_and_client(aws)
    await confirmed_user(aws, pool_id)
    first = tokens_of(await start(aws, client_id, "ana"))
    out = await user_call(
        aws,
        "GetTokensFromRefreshToken",
        {"ClientId": client_id, "RefreshToken": first["RefreshToken"]},
    )
    again = tokens_of(out)
    assert again["AccessToken"] != first["AccessToken"]
    assert "RefreshToken" not in again


async def test_refresh_through_initiate_auth_needs_the_refresh_flow_on_the_client(aws: Aws) -> None:
    pool_id, client_id = await pool_with(
        aws, {}, ["ALLOW_USER_PASSWORD_AUTH", "ALLOW_REFRESH_TOKEN_AUTH"], "both-flows"
    )
    await confirmed_user(aws, pool_id)
    first = tokens_of(await start(aws, client_id, "ana"))
    body = {
        "ClientId": client_id,
        "AuthFlow": "REFRESH_TOKEN_AUTH",
        "AuthParameters": {"REFRESH_TOKEN": first["RefreshToken"]},
    }
    assert tokens_of(await user_call(aws, "InitiateAuth", body))["AccessToken"]


async def test_refresh_token_of_another_client_or_a_made_up_one_is_refused(aws: Aws) -> None:
    pool_id, client_a = await pool_and_client(aws)
    await confirmed_user(aws, pool_id)
    token = tokens_of(await start(aws, client_a, "ana"))["RefreshToken"]
    _, client_b = await pool_with(aws, {}, ["ALLOW_REFRESH_TOKEN_AUTH"], "other-client-pool")
    other = await user_call(
        aws, "GetTokensFromRefreshToken", {"ClientId": client_b, "RefreshToken": token}
    )
    refusal_of(other, 400, "NotAuthorizedException")
    made_up = await user_call(
        aws, "GetTokensFromRefreshToken", {"ClientId": client_a, "RefreshToken": "nope"}
    )
    message = refusal_of(made_up, 400, "NotAuthorizedException")
    assert message == "Refresh Token has been revoked"


async def test_expired_refresh_token_is_refused(aws: Aws, cloud: FastAPI) -> None:
    pool_id, client_id = await pool_and_client(aws)
    await confirmed_user(aws, pool_id)
    token = tokens_of(await start(aws, client_id, "ana"))["RefreshToken"]
    async with cloud.state.sessions.begin() as session:
        await session.execute(
            update(CognitoSession).values(expires_at=datetime(2001, 1, 1, tzinfo=UTC))
        )
    out = await user_call(
        aws, "GetTokensFromRefreshToken", {"ClientId": client_id, "RefreshToken": token}
    )
    refusal_of(out, 400, "NotAuthorizedException")


async def test_refresh_for_a_disabled_user_is_refused(aws: Aws) -> None:
    pool_id, client_id = await pool_and_client(aws)
    await confirmed_user(aws, pool_id)
    token = tokens_of(await start(aws, client_id, "ana"))["RefreshToken"]
    await admin(aws, "AdminDisableUser", {"UserPoolId": pool_id, "Username": "ana"})
    out = await user_call(
        aws, "GetTokensFromRefreshToken", {"ClientId": client_id, "RefreshToken": token}
    )
    assert refusal_of(out, 400, "NotAuthorizedException") == "User is disabled."


async def test_a_new_password_is_asked_for_when_the_temporary_one_is_used(aws: Aws) -> None:
    pool_id, client_id = await pool_and_client(aws)
    await make_user(aws, pool_id, "ana")
    temp = {"UserPoolId": pool_id, "Username": "ana", "Password": PASSWORD, "Permanent": False}
    assert (await admin(aws, "AdminSetUserPassword", temp)).status_code == 200
    asked = await start(aws, client_id, "ana")
    assert asked.status_code == 200, asked.text
    assert asked.json()["ChallengeName"] == "NEW_PASSWORD_REQUIRED"
    assert asked.json()["ChallengeParameters"]["requiredAttributes"] == "[]"
    session = asked.json()["Session"]
    weak = await user_call(
        aws,
        "RespondToAuthChallenge",
        {"ClientId": client_id, **answer(session, "ana", {"NEW_PASSWORD": "weakpass"})},
    )
    refusal_of(weak, 400, "InvalidPasswordException")
    done = await user_call(
        aws,
        "RespondToAuthChallenge",
        {"ClientId": client_id, **answer(session, "ana", {"NEW_PASSWORD": FRESH})},
    )
    assert tokens_of(done)["AccessToken"]
    shown = await admin(aws, "AdminGetUser", {"UserPoolId": pool_id, "Username": "ana"})
    assert shown.json()["UserStatus"] == "CONFIRMED"


async def test_admin_flow_answers_the_new_password_challenge_in_two_calls(aws: Aws) -> None:
    pool_id, _ = await pool_and_client(aws)
    client = await admin(
        aws,
        "CreateUserPoolClient",
        {
            "UserPoolId": pool_id,
            "ClientName": "admin-web",
            "ExplicitAuthFlows": ["ALLOW_ADMIN_USER_PASSWORD_AUTH"],
        },
    )
    client_id = client.json()["UserPoolClient"]["ClientId"]
    await make_user(aws, pool_id, "ana")
    temp = {"UserPoolId": pool_id, "Username": "ana", "Password": PASSWORD, "Permanent": False}
    assert (await admin(aws, "AdminSetUserPassword", temp)).status_code == 200
    body = {
        "UserPoolId": pool_id,
        "ClientId": client_id,
        "AuthFlow": "ADMIN_USER_PASSWORD_AUTH",
        "AuthParameters": {"USERNAME": "ana", "PASSWORD": PASSWORD},
    }
    asked = await admin(aws, "AdminInitiateAuth", body)
    assert asked.json()["ChallengeName"] == "NEW_PASSWORD_REQUIRED"
    done = await admin(
        aws,
        "AdminRespondToAuthChallenge",
        {
            "UserPoolId": pool_id,
            "ClientId": client_id,
            **answer(asked.json()["Session"], "ana", {"NEW_PASSWORD": FRESH}),
        },
    )
    assert tokens_of(done)["TokenType"] == "Bearer"


async def test_admin_sign_in_to_an_unknown_client_or_another_pools_client_is_refused(
    aws: Aws,
) -> None:
    pool_id, client_id = await pool_and_client(aws)
    gone = await admin(
        aws,
        "AdminInitiateAuth",
        {"UserPoolId": pool_id, "ClientId": "0" * 26, "AuthFlow": "ADMIN_NO_SRP_AUTH"},
    )
    assert refusal_of(gone, 400, "ResourceNotFoundException") == "User pool client does not exist."
    other, _ = await pool_with(aws, {}, ["ALLOW_ADMIN_USER_PASSWORD_AUTH"], "other")
    wrong = await admin(
        aws,
        "AdminInitiateAuth",
        {"UserPoolId": other, "ClientId": client_id, "AuthFlow": "ADMIN_NO_SRP_AUTH"},
    )
    refusal_of(wrong, 400, "ResourceNotFoundException")


async def test_a_session_for_another_client_or_challenge_is_refused(aws: Aws) -> None:
    pool_id, client_a = await pool_and_client(aws)
    await make_user(aws, pool_id, "ana")
    temp = {"UserPoolId": pool_id, "Username": "ana", "Password": PASSWORD, "Permanent": False}
    await admin(aws, "AdminSetUserPassword", temp)
    session = (await start(aws, client_a, "ana")).json()["Session"]
    second = await admin(
        aws,
        "CreateUserPoolClient",
        {
            "UserPoolId": pool_id,
            "ClientName": "second",
            "ExplicitAuthFlows": ["ALLOW_USER_PASSWORD_AUTH"],
        },
    )
    client_b = second.json()["UserPoolClient"]["ClientId"]
    other_client = await user_call(
        aws,
        "RespondToAuthChallenge",
        {"ClientId": client_b, **answer(session, "ana", {"NEW_PASSWORD": FRESH})},
    )
    assert refusal_of(other_client, 400, "NotAuthorizedException") == (
        "The session is for another client."
    )
    garbage = await user_call(
        aws,
        "RespondToAuthChallenge",
        {"ClientId": client_a, **answer("not-a-session", "ana", {"NEW_PASSWORD": FRESH})},
    )
    assert refusal_of(garbage, 400, "NotAuthorizedException") == (
        "Your session has expired or is not valid."
    )
    missing = await user_call(
        aws,
        "RespondToAuthChallenge",
        {"ClientId": client_a, "ChallengeName": "NEW_PASSWORD_REQUIRED", "ChallengeResponses": {}},
    )
    assert refusal_of(missing, 400, "InvalidParameterException") == (
        "Session is required for this challenge."
    )


async def test_a_session_of_another_challenge_is_refused(aws: Aws) -> None:
    pool_id, client_id = await pool_with(
        aws, {"MfaConfiguration": "ON"}, ["ALLOW_USER_PASSWORD_AUTH"], "strict-pool"
    )
    await confirmed_user(aws, pool_id)
    setup = (await start(aws, client_id, "ana")).json()["Session"]
    out = await user_call(
        aws,
        "RespondToAuthChallenge",
        {"ClientId": client_id, **answer(setup, "ana", {"NEW_PASSWORD": FRESH})},
    )
    assert refusal_of(out, 400, "NotAuthorizedException") == "The session is for another challenge."


async def test_a_challenge_whose_user_was_deleted_is_refused_by_name(aws: Aws) -> None:
    pool_id, client_id = await pool_and_client(aws)
    await make_user(aws, pool_id, "ana")
    temp = {"UserPoolId": pool_id, "Username": "ana", "Password": PASSWORD, "Permanent": False}
    await admin(aws, "AdminSetUserPassword", temp)
    session = (await start(aws, client_id, "ana")).json()["Session"]
    await admin(aws, "AdminDeleteUser", {"UserPoolId": pool_id, "Username": "ana"})
    out = await user_call(
        aws,
        "RespondToAuthChallenge",
        {"ClientId": client_id, **answer(session, "ana", {"NEW_PASSWORD": FRESH})},
    )
    assert refusal_of(out, 400, "UserNotFoundException") == "User does not exist."


async def test_pool_that_requires_the_authenticator_sets_it_up_at_sign_in(aws: Aws) -> None:
    pool_id, client_id = await pool_with(
        aws, {"MfaConfiguration": "ON"}, ["ALLOW_USER_PASSWORD_AUTH"], "strict"
    )
    await confirmed_user(aws, pool_id)
    setup = await start(aws, client_id, "ana")
    assert setup.json()["ChallengeName"] == "MFA_SETUP"
    session = setup.json()["Session"]
    early = await user_call(
        aws,
        "RespondToAuthChallenge",
        {
            "ClientId": client_id,
            "ChallengeName": "MFA_SETUP",
            "Session": session,
            "ChallengeResponses": {},
        },
    )
    message = refusal_of(early, 400, "InvalidParameterException")
    assert message == "Set up the authenticator and check a code first."
    made = await user_call(aws, "AssociateSoftwareToken", {"Session": session})
    assert made.status_code == 200, made.text
    seed = seed_of(made.json()["SecretCode"])
    assert made.json()["Session"] == session
    proved = await user_call(
        aws, "VerifySoftwareToken", {"Session": session, "UserCode": code_for(seed)}
    )
    assert proved.json()["Status"] == "SUCCESS"
    done = await user_call(
        aws,
        "RespondToAuthChallenge",
        {
            "ClientId": client_id,
            "ChallengeName": "MFA_SETUP",
            "Session": session,
            "ChallengeResponses": {},
        },
    )
    assert tokens_of(done)["AccessToken"]


async def test_sign_in_with_a_turned_on_authenticator_asks_for_its_code(aws: Aws) -> None:
    pool_id, client_id = await pool_and_client(aws)
    await confirmed_user(aws, pool_id)
    seed = await enable_totp(aws, client_id)
    asked = await start(aws, client_id, "ana")
    assert asked.json()["ChallengeName"] == "SOFTWARE_TOKEN_MFA"
    session = asked.json()["Session"]
    wrong = await user_call(
        aws,
        "RespondToAuthChallenge",
        {
            "ClientId": client_id,
            "ChallengeName": "SOFTWARE_TOKEN_MFA",
            "Session": session,
            "ChallengeResponses": {"SOFTWARE_TOKEN_MFA_CODE": WRONG, "USERNAME": "ana"},
        },
    )
    message = refusal_of(wrong, 400, "CodeMismatchException")
    assert message == "Invalid code received for user."
    right = await user_call(
        aws,
        "RespondToAuthChallenge",
        {
            "ClientId": client_id,
            "ChallengeName": "SOFTWARE_TOKEN_MFA",
            "Session": session,
            "ChallengeResponses": {"SOFTWARE_TOKEN_MFA_CODE": code_for(seed, 1), "USERNAME": "ana"},
        },
    )
    assert tokens_of(right)["RefreshToken"]


async def test_a_code_cannot_be_used_twice(aws: Aws) -> None:
    pool_id, client_id = await pool_and_client(aws)
    await confirmed_user(aws, pool_id)
    seed = await enable_totp(aws, client_id)
    code = code_for(seed, 1)

    async def second_factor() -> httpx.Response:
        session = (await start(aws, client_id, "ana")).json()["Session"]
        return await user_call(
            aws,
            "RespondToAuthChallenge",
            {
                "ClientId": client_id,
                "ChallengeName": "SOFTWARE_TOKEN_MFA",
                "Session": session,
                "ChallengeResponses": {"SOFTWARE_TOKEN_MFA_CODE": code},
            },
        )

    assert tokens_of(await second_factor())["AccessToken"]
    spent = await second_factor()
    assert refusal_of(spent, 400, "CodeMismatchException") == "Invalid code received for user."


async def test_five_wrong_codes_lock_the_sign_in_even_for_the_right_code(aws: Aws) -> None:
    pool_id, client_id = await pool_and_client(aws)
    await confirmed_user(aws, pool_id)
    seed = await enable_totp(aws, client_id)
    session = (await start(aws, client_id, "ana")).json()["Session"]

    def respond(code: str) -> Awaitable[httpx.Response]:
        return user_call(
            aws,
            "RespondToAuthChallenge",
            {
                "ClientId": client_id,
                "ChallengeName": "SOFTWARE_TOKEN_MFA",
                "Session": session,
                "ChallengeResponses": {"SOFTWARE_TOKEN_MFA_CODE": code},
            },
        )

    for _ in range(5):
        refusal_of(await respond(WRONG), 400, "CodeMismatchException")
    locked = await respond(code_for(seed, 1))
    assert refusal_of(locked, 400, "NotAuthorizedException") == "Incorrect username or password."


async def test_user_deleted_while_a_code_is_asked_for_is_refused(aws: Aws) -> None:
    pool_id, client_id = await pool_and_client(aws)
    await confirmed_user(aws, pool_id)
    await enable_totp(aws, client_id)
    session = (await start(aws, client_id, "ana")).json()["Session"]
    await admin(aws, "AdminDeleteUser", {"UserPoolId": pool_id, "Username": "ana"})
    out = await user_call(
        aws,
        "RespondToAuthChallenge",
        {
            "ClientId": client_id,
            "ChallengeName": "SOFTWARE_TOKEN_MFA",
            "Session": session,
            "ChallengeResponses": {"SOFTWARE_TOKEN_MFA_CODE": WRONG},
        },
    )
    assert refusal_of(out, 400, "UserNotFoundException") == "User does not exist."


async def test_challenges_this_machine_does_not_answer_are_refused_by_name(aws: Aws) -> None:
    _, client_id = await pool_and_client(aws)
    sms = await user_call(
        aws,
        "RespondToAuthChallenge",
        {"ClientId": client_id, "ChallengeName": "SMS_MFA", "ChallengeResponses": {}},
    )
    refusal_of(sms, 400, "OperationNotEnabledException")
    unknown = await user_call(
        aws,
        "RespondToAuthChallenge",
        {"ClientId": client_id, "ChallengeName": "GUESSED", "ChallengeResponses": {}},
    )
    message = refusal_of(unknown, 400, "InvalidParameterException")
    assert message == "GUESSED is not a challenge of this machine."


async def test_admin_answer_for_an_unknown_client_is_refused_by_name(aws: Aws) -> None:
    pool_id, _ = await pool_and_client(aws)
    out = await admin(
        aws,
        "AdminRespondToAuthChallenge",
        {
            "UserPoolId": pool_id,
            "ClientId": "0" * 26,
            "ChallengeName": "NEW_PASSWORD_REQUIRED",
            "Session": "unused",
            "ChallengeResponses": {},
        },
    )
    assert refusal_of(out, 400, "ResourceNotFoundException") == "User pool client does not exist."
