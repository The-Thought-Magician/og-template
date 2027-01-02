"""The calls a user makes for themselves with an access token, and the authenticator set-up that a
Session allows before any token exists. Each test makes the user over the server and checks what
the user gets back."""

import httpx
import pytest

from app.cloud.identity import amazon_refused as refused_by

from .conftest import Aws
from .test_identity_amazon_api import PASSWORD, admin, aws, pool_and_client, user_call  # noqa: F401
from .test_identity_amazon_mfa_cov import user_with_token
from .test_identity_amazon_signin_cov import (
    code_for,
    confirmed_user,
    enable_totp,
    pool_with,
    seed_of,
    start,
    tokens_of,
)
from .test_identity_amazon_users_cov import (  # noqa: F401
    FakeMail,
    mail_on,
    mailer,
    make_user,
)

FRESH = "Fresh-horse-2!"
EMAIL = "ana@example.test"
NEW_EMAIL = "ana.new@example.test"
ONLY_EMAIL = "Only the email attribute can be verified on this machine."


def refusal_of(out: httpx.Response, status: int, code: str) -> str:
    assert out.status_code == status, out.text
    assert out.json()["__type"] == code
    return str(out.json()["message"])


def attributes_of(out: httpx.Response) -> dict[str, str]:
    assert out.status_code == 200, out.text
    return {a["Name"]: a["Value"] for a in out.json()["UserAttributes"]}


async def emailed_user(aws: Aws, pool_id: str, client_id: str) -> str:
    """A confirmed user 'ana' with an email address, signed in; returns the access token."""
    made = await make_user(aws, pool_id, "ana", UserAttributes=[{"Name": "email", "Value": EMAIL}])
    assert made.status_code == 200, made.text
    set_it = {"UserPoolId": pool_id, "Username": "ana", "Password": PASSWORD, "Permanent": True}
    assert (await admin(aws, "AdminSetUserPassword", set_it)).status_code == 200
    return tokens_of(await start(aws, client_id, "ana"))["AccessToken"]


async def mfa_pool_with_user(aws: Aws) -> tuple[str, str, str]:
    """A pool that asks every user to set up an authenticator, and its confirmed user 'ana'."""
    pool_id, client_id = await pool_with(
        aws, {"MfaConfiguration": "ON"}, ["ALLOW_USER_PASSWORD_AUTH"], "strict"
    )
    await confirmed_user(aws, pool_id, "ana")
    setup = await start(aws, client_id, "ana")
    assert setup.json()["ChallengeName"] == "MFA_SETUP"
    return pool_id, client_id, setup.json()["Session"]


async def test_a_user_deletes_their_own_account_and_the_admin_no_longer_finds_it(aws: Aws) -> None:
    pool_id, client_id = await pool_and_client(aws)
    await confirmed_user(aws, pool_id, "ana")
    access = tokens_of(await start(aws, client_id, "ana"))["AccessToken"]
    gone = await user_call(aws, "DeleteUser", {"AccessToken": access})
    assert gone.status_code == 200, gone.text
    found = await admin(aws, "AdminGetUser", {"UserPoolId": pool_id, "Username": "ana"})
    assert refusal_of(found, 400, "UserNotFoundException") == "User does not exist."


async def test_a_user_reads_their_own_attributes_under_the_user_attribute_list(aws: Aws) -> None:
    _, access = await user_with_token(aws)
    me = await user_call(aws, "GetUser", {"AccessToken": access})
    assert me.status_code == 200, me.text
    assert me.json()["Username"] == "ana"
    assert "Attributes" not in me.json()
    assert attributes_of(me)["sub"]


async def test_a_user_cannot_set_an_attribute_the_server_sets(aws: Aws) -> None:
    _, access = await user_with_token(aws)
    body = {"AccessToken": access, "UserAttributes": [{"Name": "sub", "Value": "x"}]}
    out = await user_call(aws, "UpdateUserAttributes", body)
    message = refusal_of(out, 400, "InvalidParameterException")
    assert message == "The attribute is set by the server and cannot be given."


async def test_a_user_sets_an_attribute_and_removes_it_but_never_sub(aws: Aws) -> None:
    _, access = await user_with_token(aws)
    body = {"AccessToken": access, "UserAttributes": [{"Name": "nickname", "Value": "Ani"}]}
    set_it = await user_call(aws, "UpdateUserAttributes", body)
    assert set_it.status_code == 200, set_it.text
    assert set_it.json() == {"CodeDeliveryDetailsList": []}
    assert (
        attributes_of(await user_call(aws, "GetUser", {"AccessToken": access}))["nickname"] == "Ani"
    )
    removed = await user_call(
        aws, "DeleteUserAttributes", {"AccessToken": access, "UserAttributeNames": ["nickname"]}
    )
    assert removed.status_code == 200, removed.text
    left = attributes_of(await user_call(aws, "GetUser", {"AccessToken": access}))
    assert "nickname" not in left
    sub = await user_call(
        aws, "DeleteUserAttributes", {"AccessToken": access, "UserAttributeNames": ["sub"]}
    )
    message = refusal_of(sub, 400, "InvalidParameterException")
    assert message == "The attribute sub cannot be removed."


async def test_an_email_change_is_confirmed_by_the_code_mailed_to_the_new_address(
    aws: Aws, mailer: FakeMail
) -> None:
    pool_id, client_id = await pool_and_client(aws)
    access = await emailed_user(aws, pool_id, client_id)
    body = {"AccessToken": access, "UserAttributes": [{"Name": "email", "Value": NEW_EMAIL}]}
    asked = await user_call(aws, "UpdateUserAttributes", body)
    assert asked.status_code == 200, asked.text
    assert len(asked.json()["CodeDeliveryDetailsList"]) == 1
    check = {"AccessToken": access, "AttributeName": "email", "Code": mailer.code()}
    verified = await user_call(aws, "VerifyUserAttribute", check)
    assert verified.status_code == 200, verified.text
    attrs = attributes_of(await user_call(aws, "GetUser", {"AccessToken": access}))
    assert attrs["email"] == NEW_EMAIL
    assert attrs["email_verified"] == "true"


async def test_an_email_that_does_not_change_sends_no_code(aws: Aws, mailer: FakeMail) -> None:
    pool_id, client_id = await pool_and_client(aws)
    access = await emailed_user(aws, pool_id, client_id)
    same = {"AccessToken": access, "UserAttributes": [{"Name": "email", "Value": EMAIL}]}
    out = await user_call(aws, "UpdateUserAttributes", same)
    assert out.json() == {"CodeDeliveryDetailsList": []}
    assert mailer.sent == []


async def test_the_email_code_goes_to_the_users_own_address_and_verifies_it(
    aws: Aws, mailer: FakeMail
) -> None:
    pool_id, client_id = await pool_and_client(aws)
    access = await emailed_user(aws, pool_id, client_id)
    body = {"AccessToken": access, "AttributeName": "email"}
    sent = await user_call(aws, "GetUserAttributeVerificationCode", body)
    assert sent.status_code == 200, sent.text
    assert "CodeDeliveryDetails" in sent.json()
    assert len(mailer.sent) == 1
    verified = await user_call(
        aws,
        "VerifyUserAttribute",
        {"AccessToken": access, "AttributeName": "email", "Code": mailer.code()},
    )
    assert verified.status_code == 200, verified.text
    attrs = attributes_of(await user_call(aws, "GetUser", {"AccessToken": access}))
    assert attrs["email_verified"] == "true"


async def test_a_user_without_an_email_gets_no_verification_code(aws: Aws) -> None:
    _, access = await user_with_token(aws)
    body = {"AccessToken": access, "AttributeName": "email"}
    out = await user_call(aws, "GetUserAttributeVerificationCode", body)
    message = refusal_of(out, 400, "InvalidParameterException")
    assert message == "The user has no email to send a code to."


async def test_only_the_email_attribute_can_be_verified_on_this_machine(aws: Aws) -> None:
    _, access = await user_with_token(aws)
    sent = await user_call(
        aws, "GetUserAttributeVerificationCode", {"AccessToken": access, "AttributeName": "name"}
    )
    assert refusal_of(sent, 400, "OperationNotEnabledException") == ONLY_EMAIL
    checked = await user_call(
        aws,
        "VerifyUserAttribute",
        {"AccessToken": access, "AttributeName": "name", "Code": "123456"},
    )
    assert refusal_of(checked, 400, "OperationNotEnabledException") == ONLY_EMAIL


async def test_a_user_changes_the_password_with_the_old_one_and_signs_in_with_the_new(
    aws: Aws,
) -> None:
    client_id, access = await user_with_token(aws)
    body = {"AccessToken": access, "PreviousPassword": PASSWORD, "ProposedPassword": FRESH}
    changed = await user_call(aws, "ChangePassword", body)
    assert changed.status_code == 200, changed.text
    signed = await start(aws, client_id, "ana", password=FRESH)
    assert "AuthenticationResult" in signed.json()


async def test_a_session_for_another_challenge_cannot_set_up_an_authenticator(aws: Aws) -> None:
    pool_id, client_id = await pool_and_client(aws)
    await confirmed_user(aws, pool_id, "ana")
    await enable_totp(aws, client_id)
    asked = await start(aws, client_id, "ana")
    assert asked.json()["ChallengeName"] == "SOFTWARE_TOKEN_MFA"
    out = await user_call(aws, "AssociateSoftwareToken", {"Session": asked.json()["Session"]})
    message = refusal_of(out, 400, "NotAuthorizedException")
    assert message == "The session is not for setting up a token."


async def test_a_garbled_session_is_refused_as_expired(aws: Aws) -> None:
    out = await user_call(aws, "AssociateSoftwareToken", {"Session": "not-a-session"})
    message = refusal_of(out, 400, "NotAuthorizedException")
    assert message == "Your session has expired or is not valid."


async def test_a_setup_session_for_a_pool_that_was_deleted_is_refused(aws: Aws) -> None:
    pool_id, _, session = await mfa_pool_with_user(aws)
    gone = await admin(aws, "DeleteUserPool", {"UserPoolId": pool_id})
    assert gone.status_code == 200, gone.text
    out = await user_call(aws, "AssociateSoftwareToken", {"Session": session})
    message = refusal_of(out, 400, "NotAuthorizedException")
    assert message == "Your session has expired or is not valid."


async def test_a_setup_session_for_a_user_who_was_deleted_is_refused(aws: Aws) -> None:
    pool_id, _, session = await mfa_pool_with_user(aws)
    gone = await admin(aws, "AdminDeleteUser", {"UserPoolId": pool_id, "Username": "ana"})
    assert gone.status_code == 200, gone.text
    out = await user_call(aws, "AssociateSoftwareToken", {"Session": session})
    message = refusal_of(out, 400, "NotAuthorizedException")
    assert message == "Your session has expired or is not valid."


async def test_a_setup_session_cannot_replace_the_authenticator_once_it_is_on(aws: Aws) -> None:
    _, _, session = await mfa_pool_with_user(aws)
    made = await user_call(aws, "AssociateSoftwareToken", {"Session": session})
    assert made.status_code == 200, made.text
    seed = seed_of(made.json()["SecretCode"])
    proved = await user_call(
        aws, "VerifySoftwareToken", {"Session": session, "UserCode": code_for(seed)}
    )
    assert proved.json()["Status"] == "SUCCESS"
    again = await user_call(aws, "AssociateSoftwareToken", {"Session": session})
    message = refusal_of(again, 400, "NotAuthorizedException")
    assert message == "The authenticator is already set up."


async def test_a_device_name_for_the_authenticator_is_refused(aws: Aws) -> None:
    _, access = await user_with_token(aws)
    body = {"AccessToken": access, "UserCode": "123456", "FriendlyDeviceName": "phone"}
    out = await user_call(aws, "VerifySoftwareToken", body)
    message = refusal_of(out, 400, "OperationNotEnabledException")
    assert message == "Device names are not kept on this machine."


@pytest.mark.parametrize(
    ("kind", "reason"),
    [
        ("SMSMfaSettings", refused_by.SMS),
        ("EmailMfaSettings", refused_by.EMAIL_OTP),
        ("WebAuthnMfaSettings", refused_by.WEBAUTHN),
    ],
)
async def test_a_user_cannot_turn_on_a_kind_of_mfa_this_machine_does_not_run(
    aws: Aws, kind: str, reason: str
) -> None:
    _, access = await user_with_token(aws)
    out = await user_call(
        aws, "SetUserMFAPreference", {"AccessToken": access, kind: {"Enabled": True}}
    )
    assert refusal_of(out, 400, "OperationNotEnabledException") == reason


async def test_an_admin_cannot_turn_on_text_message_mfa_for_a_user(aws: Aws) -> None:
    pool_id, _ = await pool_and_client(aws)
    made = await make_user(aws, pool_id, "ana")
    assert made.status_code == 200, made.text
    body = {"UserPoolId": pool_id, "Username": "ana", "SMSMfaSettings": {"Enabled": True}}
    out = await admin(aws, "AdminSetUserMFAPreference", body)
    assert refusal_of(out, 400, "OperationNotEnabledException") == refused_by.SMS


async def test_the_software_token_setting_must_be_a_structure(aws: Aws) -> None:
    _, access = await user_with_token(aws)
    body = {"AccessToken": access, "SoftwareTokenMfaSettings": "yes"}
    out = await user_call(aws, "SetUserMFAPreference", body)
    message = refusal_of(out, 400, "InvalidParameterException")
    assert message == "SoftwareTokenMfaSettings must be a structure."


async def test_a_preference_with_nothing_to_set_changes_nothing_and_succeeds(aws: Aws) -> None:
    _, access = await user_with_token(aws)
    out = await user_call(aws, "SetUserMFAPreference", {"AccessToken": access})
    assert out.status_code == 200, out.text
    assert out.json() == {}


async def test_an_admin_preference_for_an_unknown_user_is_refused(aws: Aws) -> None:
    pool_id, _ = await pool_and_client(aws)
    body = {
        "UserPoolId": pool_id,
        "Username": "nobody",
        "SoftwareTokenMfaSettings": {"Enabled": True},
    }
    out = await admin(aws, "AdminSetUserMFAPreference", body)
    assert refusal_of(out, 400, "UserNotFoundException") == "User does not exist."
