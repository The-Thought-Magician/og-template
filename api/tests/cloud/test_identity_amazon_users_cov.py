"""The Cognito user calls of an admin and a sign-up, over the server: sign-up and its codes, admin
creation and reading, attributes, enabling, passwords, listing and groups. The fixtures are those
of the Amazon call tests; mail is on only where a test says so, and its sender is a fake."""

import re
from collections.abc import Iterator
from typing import Any

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy import select

from app.cloud.identity import settings_amazon
from app.cloud.identity.tables_amazon import CognitoUser

from .conftest import Aws
from .test_identity_amazon_api import (  # noqa: F401  (the fixtures and helpers of the Cognito call tests)
    PASSWORD,
    admin,
    aws,
    pool_and_client,
    user_call,
)

CODE = re.compile(r"Your code is (\d{6})\.")


class FakeMail:
    def __init__(self) -> None:
        self.sent: list[Any] = []

    async def send(self, email: Any) -> None:
        self.sent.append(email)

    def code(self) -> str:
        """The six digits of the last code mailed."""
        found = CODE.search(self.sent[-1].text)
        assert found is not None
        return found.group(1)


@pytest.fixture
def mail_on(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """Codes and invitations are mailed: the setting is on for the test, then read again."""
    monkeypatch.setenv("IDENTITY_AMAZON_EMAIL", "true")
    settings_amazon.amazon_settings.cache_clear()
    yield
    settings_amazon.amazon_settings.cache_clear()


@pytest.fixture
def mailer(cloud: FastAPI, mail_on: None) -> FakeMail:
    cloud.state.email = FakeMail()
    return cloud.state.email


async def make_user(aws: Aws, pool_id: str, name: str, **extra: Any) -> httpx.Response:
    body = {"UserPoolId": pool_id, "Username": name, "MessageAction": "SUPPRESS"} | extra
    return await admin(aws, "AdminCreateUser", body)


async def status_of(aws: Aws, pool_id: str, name: str) -> dict[str, Any]:
    got = await admin(aws, "AdminGetUser", {"UserPoolId": pool_id, "Username": name})
    assert got.status_code == 200, got.text
    return got.json()


async def attribute(aws: Aws, pool_id: str, name: str, attr: str) -> str | None:
    found = (await status_of(aws, pool_id, name))["UserAttributes"]
    return next((a["Value"] for a in found if a["Name"] == attr), None)


async def hidden_client(aws: Aws, pool_id: str) -> str:
    made = await admin(
        aws,
        "CreateUserPoolClient",
        {
            "UserPoolId": pool_id,
            "ClientName": "hiding",
            "ExplicitAuthFlows": ["ALLOW_USER_PASSWORD_AUTH"],
            "PreventUserExistenceErrors": "ENABLED",
        },
    )
    assert made.status_code == 200, made.text
    return made.json()["UserPoolClient"]["ClientId"]


def refusal_of(out: httpx.Response, status: int, code: str) -> None:
    assert out.status_code == status, out.text
    assert out.json()["__type"] == code


async def test_user_with_a_software_token_shows_its_mfa_setting(aws: Aws, cloud: FastAPI) -> None:
    pool_id, _ = await pool_and_client(aws)
    await make_user(aws, pool_id, "ana")
    async with cloud.state.sessions.begin() as session:
        user = await session.scalar(select(CognitoUser).where(CognitoUser.username == "ana"))
        assert user is not None
        user.mfa_on = True
    shown = await status_of(aws, pool_id, "ana")
    assert shown["PreferredMfaSetting"] == "SOFTWARE_TOKEN_MFA"
    assert shown["UserMFASettingList"] == ["SOFTWARE_TOKEN_MFA"]


async def test_user_without_a_software_token_shows_no_mfa_setting(aws: Aws) -> None:
    pool_id, _ = await pool_and_client(aws)
    await make_user(aws, pool_id, "ana")
    shown = await status_of(aws, pool_id, "ana")
    assert "PreferredMfaSetting" not in shown
    assert shown["UserStatus"] == "FORCE_CHANGE_PASSWORD"


async def test_admin_created_user_takes_a_temporary_password_that_meets_the_policy(
    aws: Aws,
) -> None:
    pool_id, _ = await pool_and_client(aws)
    weak = await make_user(aws, pool_id, "ana", TemporaryPassword="short")
    refusal_of(weak, 400, "InvalidPasswordException")
    kept = await make_user(aws, pool_id, "ana", TemporaryPassword=PASSWORD)
    assert kept.status_code == 200, kept.text
    assert kept.json()["User"]["Username"] == "ana"


async def test_admin_create_refuses_a_name_already_taken(aws: Aws) -> None:
    pool_id, _ = await pool_and_client(aws)
    await make_user(aws, pool_id, "ana")
    again = await make_user(aws, pool_id, "ana")
    refusal_of(again, 400, "UsernameExistsException")


async def test_admin_create_refuses_text_messages(aws: Aws) -> None:
    pool_id, _ = await pool_and_client(aws)
    out = await make_user(aws, pool_id, "ana", DesiredDeliveryMediums=["SMS"])
    refusal_of(out, 400, "OperationNotEnabledException")


async def test_admin_create_refuses_an_unknown_message_action(aws: Aws) -> None:
    pool_id, _ = await pool_and_client(aws)
    out = await make_user(aws, pool_id, "ana", MessageAction="SHOUT")
    refusal_of(out, 400, "InvalidParameterException")


async def test_admin_create_refuses_a_user_with_a_sub_attribute(aws: Aws) -> None:
    pool_id, _ = await pool_and_client(aws)
    out = await make_user(aws, pool_id, "ana", UserAttributes=[{"Name": "sub", "Value": "x"}])
    refusal_of(out, 400, "InvalidParameterException")


async def test_admin_create_with_an_email_and_mail_off_is_refused_and_makes_no_user(
    aws: Aws,
) -> None:
    pool_id, _ = await pool_and_client(aws)
    attrs = [{"Name": "email", "Value": "ana@example.test"}]
    out = await make_user(aws, pool_id, "ana", MessageAction="RESEND", UserAttributes=attrs)
    refusal_of(out, 400, "CodeDeliveryFailureException")
    gone = await admin(aws, "AdminGetUser", {"UserPoolId": pool_id, "Username": "ana"})
    refusal_of(gone, 400, "UserNotFoundException")


async def test_admin_create_with_suppressed_messages_sends_nothing_and_succeeds(
    aws: Aws,
) -> None:
    pool_id, _ = await pool_and_client(aws)
    attrs = [{"Name": "email", "Value": "ana@example.test"}]
    out = await make_user(aws, pool_id, "ana", UserAttributes=attrs)
    assert out.status_code == 200, out.text


async def test_admin_create_mails_the_invitation_with_the_temporary_password(
    aws: Aws, mailer: FakeMail
) -> None:
    pool_id, _ = await pool_and_client(aws)
    attrs = [{"Name": "email", "Value": "ana@example.test"}]
    out = await make_user(
        aws,
        pool_id,
        "ana",
        MessageAction="RESEND",
        TemporaryPassword=PASSWORD,
        UserAttributes=attrs,
    )
    assert out.status_code == 200, out.text
    assert len(mailer.sent) == 1
    invite = mailer.sent[0]
    assert invite.subject == "Welcome" and invite.to == "ana@example.test"
    assert "ana" in invite.text and PASSWORD in invite.text


async def test_admin_get_of_an_unknown_name_is_refused(aws: Aws) -> None:
    pool_id, _ = await pool_and_client(aws)
    out = await admin(aws, "AdminGetUser", {"UserPoolId": pool_id, "Username": "nobody"})
    refusal_of(out, 400, "UserNotFoundException")


async def test_admin_delete_removes_the_user(aws: Aws) -> None:
    pool_id, _ = await pool_and_client(aws)
    await make_user(aws, pool_id, "ana")
    deleted = await admin(aws, "AdminDeleteUser", {"UserPoolId": pool_id, "Username": "ana"})
    assert deleted.status_code == 200, deleted.text
    gone = await admin(aws, "AdminGetUser", {"UserPoolId": pool_id, "Username": "ana"})
    refusal_of(gone, 400, "UserNotFoundException")


async def test_admin_set_password_refuses_a_weak_one_and_sets_the_status_asked_for(
    aws: Aws,
) -> None:
    pool_id, _ = await pool_and_client(aws)
    await make_user(aws, pool_id, "ana")
    base = {"UserPoolId": pool_id, "Username": "ana"}
    weak = await admin(aws, "AdminSetUserPassword", base | {"Password": "short"})
    refusal_of(weak, 400, "InvalidPasswordException")
    kept = await admin(
        aws, "AdminSetUserPassword", base | {"Password": PASSWORD, "Permanent": True}
    )
    assert kept.status_code == 200, kept.text
    assert (await status_of(aws, pool_id, "ana"))["UserStatus"] == "CONFIRMED"
    temporary = await admin(aws, "AdminSetUserPassword", base | {"Password": PASSWORD})
    assert temporary.status_code == 200, temporary.text
    assert (await status_of(aws, pool_id, "ana"))["UserStatus"] == "FORCE_CHANGE_PASSWORD"


async def test_admin_disables_and_enables_a_user(aws: Aws) -> None:
    pool_id, _ = await pool_and_client(aws)
    await make_user(aws, pool_id, "ana")
    base = {"UserPoolId": pool_id, "Username": "ana"}
    assert (await admin(aws, "AdminDisableUser", base)).status_code == 200
    assert (await status_of(aws, pool_id, "ana"))["Enabled"] is False
    assert (await admin(aws, "AdminEnableUser", base)).status_code == 200
    assert (await status_of(aws, pool_id, "ana"))["Enabled"] is True


async def test_admin_update_sets_attributes_and_unverifies_a_changed_email(aws: Aws) -> None:
    pool_id, _ = await pool_and_client(aws)
    await make_user(aws, pool_id, "ana")
    base = {"UserPoolId": pool_id, "Username": "ana"}
    first = [{"Name": "email", "Value": "ana@example.test"}]
    await admin(aws, "AdminUpdateUserAttributes", base | {"UserAttributes": first})
    verified = [{"Name": "email_verified", "Value": "true"}]
    await admin(aws, "AdminUpdateUserAttributes", base | {"UserAttributes": verified})
    # The same address again keeps its verified flag.
    await admin(aws, "AdminUpdateUserAttributes", base | {"UserAttributes": first})
    assert await attribute(aws, pool_id, "ana", "email_verified") == "true"
    moved = [{"Name": "email", "Value": "ana@other.test"}]
    await admin(aws, "AdminUpdateUserAttributes", base | {"UserAttributes": moved})
    assert await attribute(aws, pool_id, "ana", "email_verified") == "false"
    assert await attribute(aws, pool_id, "ana", "email") == "ana@other.test"


async def test_admin_update_refuses_the_sub_attribute(aws: Aws) -> None:
    pool_id, _ = await pool_and_client(aws)
    await make_user(aws, pool_id, "ana")
    out = await admin(
        aws,
        "AdminUpdateUserAttributes",
        {
            "UserPoolId": pool_id,
            "Username": "ana",
            "UserAttributes": [{"Name": "sub", "Value": "x"}],
        },
    )
    refusal_of(out, 400, "InvalidParameterException")


async def test_admin_delete_attributes_removes_the_named_ones_and_keeps_sub(aws: Aws) -> None:
    pool_id, _ = await pool_and_client(aws)
    attrs = [{"Name": "nickname", "Value": "Ann"}, {"Name": "locale", "Value": "en"}]
    await make_user(aws, pool_id, "ana", UserAttributes=attrs)
    base = {"UserPoolId": pool_id, "Username": "ana"}
    removed = await admin(
        aws, "AdminDeleteUserAttributes", base | {"UserAttributeNames": ["locale"]}
    )
    assert removed.status_code == 200, removed.text
    assert await attribute(aws, pool_id, "ana", "locale") is None
    assert await attribute(aws, pool_id, "ana", "nickname") == "Ann"
    assert await attribute(aws, pool_id, "ana", "sub") is not None
    refused = await admin(aws, "AdminDeleteUserAttributes", base | {"UserAttributeNames": ["sub"]})
    refusal_of(refused, 400, "InvalidParameterException")


async def test_list_users_keeps_only_the_attributes_asked_for(aws: Aws) -> None:
    pool_id, _ = await pool_and_client(aws)
    attrs = [{"Name": "nickname", "Value": "Ann"}, {"Name": "email", "Value": "a@example.test"}]
    await make_user(aws, pool_id, "ana", UserAttributes=attrs)
    only = await admin(
        aws,
        "ListUsers",
        {"UserPoolId": pool_id, "Limit": 5, "AttributesToGet": ["email"]},
    )
    assert only.status_code == 200, only.text
    names = [a["Name"] for a in only.json()["Users"][0]["Attributes"]]
    assert names == ["email"]
    everything = await admin(aws, "ListUsers", {"UserPoolId": pool_id, "Limit": 5})
    assert "nickname" in [a["Name"] for a in everything.json()["Users"][0]["Attributes"]]


async def test_list_users_pages_through_every_user_in_order(aws: Aws) -> None:
    pool_id, _ = await pool_and_client(aws)
    for name in ("ana", "bo", "cy"):
        await make_user(aws, pool_id, name)
    first = await admin(aws, "ListUsers", {"UserPoolId": pool_id, "Limit": 2})
    assert [u["Username"] for u in first.json()["Users"]] == ["ana", "bo"]
    token = first.json()["PaginationToken"]
    second = await admin(
        aws, "ListUsers", {"UserPoolId": pool_id, "Limit": 2, "PaginationToken": token}
    )
    assert [u["Username"] for u in second.json()["Users"]] == ["cy"]
    assert "PaginationToken" not in second.json()


async def test_list_users_refuses_a_filter_a_missing_limit_and_a_foreign_token(
    aws: Aws,
) -> None:
    pool_id, _ = await pool_and_client(aws)
    other_id, _ = await pool_and_client_named(aws, "other-users")
    for name in ("ana", "bo"):
        await make_user(aws, pool_id, name)
        await make_user(aws, other_id, name)
    filtered = await admin(
        aws, "ListUsers", {"UserPoolId": pool_id, "Limit": 5, "Filter": 'username = "ana"'}
    )
    refusal_of(filtered, 400, "OperationNotEnabledException")
    no_limit = await admin(aws, "ListUsers", {"UserPoolId": pool_id})
    refusal_of(no_limit, 400, "InvalidParameterException")
    page = await admin(aws, "ListUsers", {"UserPoolId": pool_id, "Limit": 1})
    foreign = await admin(
        aws,
        "ListUsers",
        {"UserPoolId": other_id, "Limit": 1, "PaginationToken": page.json()["PaginationToken"]},
    )
    refusal_of(foreign, 400, "InvalidParameterException")


async def pool_and_client_named(aws: Aws, name: str) -> tuple[str, str]:
    made = await admin(aws, "CreateUserPool", {"PoolName": name})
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
    return pool_id, client.json()["UserPoolClient"]["ClientId"]


async def test_sign_up_without_a_password_makes_an_unconfirmed_user(aws: Aws) -> None:
    pool_id, client_id = await pool_and_client(aws)
    out = await user_call(aws, "SignUp", {"ClientId": client_id, "Username": "cy"})
    assert out.status_code == 200, out.text
    assert out.json()["UserConfirmed"] is False
    assert out.json()["UserSub"]
    assert (await status_of(aws, pool_id, "cy"))["UserStatus"] == "UNCONFIRMED"


async def test_sign_up_refuses_a_weak_password(aws: Aws) -> None:
    _, client_id = await pool_and_client(aws)
    out = await user_call(
        aws, "SignUp", {"ClientId": client_id, "Username": "cy", "Password": "short"}
    )
    refusal_of(out, 400, "InvalidPasswordException")


async def test_sign_up_of_a_taken_name_is_refused_unless_the_client_hides_names(
    aws: Aws,
) -> None:
    pool_id, client_id = await pool_and_client(aws)
    await make_user(aws, pool_id, "ana")
    taken = await user_call(aws, "SignUp", {"ClientId": client_id, "Username": "ana"})
    refusal_of(taken, 400, "UsernameExistsException")
    hiding = await hidden_client(aws, pool_id)
    shown = await user_call(aws, "SignUp", {"ClientId": hiding, "Username": "ana"})
    assert shown.status_code == 200, shown.text
    assert shown.json()["UserConfirmed"] is False


async def test_sign_up_with_an_email_mails_a_code_that_confirms_the_user(
    aws: Aws, mailer: FakeMail
) -> None:
    pool_id, client_id = await pool_and_client(aws)
    attrs = [{"Name": "email", "Value": "ana@example.test"}]
    out = await user_call(
        aws,
        "SignUp",
        {"ClientId": client_id, "Username": "ana", "Password": PASSWORD, "UserAttributes": attrs},
    )
    assert out.status_code == 200, out.text
    assert out.json()["CodeDeliveryDetails"]["DeliveryMedium"] == "EMAIL"
    assert out.json()["CodeDeliveryDetails"]["Destination"] == "a***@e***"
    confirmed = await user_call(
        aws,
        "ConfirmSignUp",
        {"ClientId": client_id, "Username": "ana", "ConfirmationCode": mailer.code()},
    )
    assert confirmed.status_code == 200, confirmed.text
    shown = await status_of(aws, pool_id, "ana")
    assert shown["UserStatus"] == "CONFIRMED"
    assert await attribute(aws, pool_id, "ana", "email_verified") == "true"


async def test_confirming_with_a_wrong_code_is_refused(aws: Aws, mailer: FakeMail) -> None:
    _, client_id = await pool_and_client(aws)
    attrs = [{"Name": "email", "Value": "ana@example.test"}]
    await user_call(
        aws,
        "SignUp",
        {"ClientId": client_id, "Username": "ana", "Password": PASSWORD, "UserAttributes": attrs},
    )
    wrong = "000000" if mailer.code() != "000000" else "111111"
    out = await user_call(
        aws,
        "ConfirmSignUp",
        {"ClientId": client_id, "Username": "ana", "ConfirmationCode": wrong},
    )
    refusal_of(out, 400, "CodeMismatchException")


async def test_confirming_an_unknown_name_is_refused_unless_the_client_hides_names(
    aws: Aws,
) -> None:
    pool_id, client_id = await pool_and_client(aws)
    body = {"ClientId": client_id, "Username": "nobody", "ConfirmationCode": "123456"}
    refusal_of(await user_call(aws, "ConfirmSignUp", body), 400, "UserNotFoundException")
    hiding = await hidden_client(aws, pool_id)
    refusal_of(
        await user_call(aws, "ConfirmSignUp", body | {"ClientId": hiding}),
        400,
        "CodeMismatchException",
    )


async def test_confirming_a_confirmed_user_is_refused(aws: Aws) -> None:
    pool_id, client_id = await pool_and_client(aws)
    await user_call(aws, "SignUp", {"ClientId": client_id, "Username": "ana", "Password": PASSWORD})
    admin_confirm = await admin(
        aws, "AdminConfirmSignUp", {"UserPoolId": pool_id, "Username": "ana"}
    )
    assert admin_confirm.status_code == 200, admin_confirm.text
    again = await admin(aws, "AdminConfirmSignUp", {"UserPoolId": pool_id, "Username": "ana"})
    refusal_of(again, 400, "NotAuthorizedException")
    out = await user_call(
        aws,
        "ConfirmSignUp",
        {"ClientId": client_id, "Username": "ana", "ConfirmationCode": "123456"},
    )
    refusal_of(out, 400, "NotAuthorizedException")
    assert "Current status is CONFIRMED" in out.json()["message"]


async def test_confirming_a_user_with_no_email_sets_no_verified_flag(
    aws: Aws, mailer: FakeMail
) -> None:
    pool_id, client_id = await pool_and_client(aws)
    attrs = [{"Name": "email", "Value": "ana@example.test"}]
    await user_call(
        aws,
        "SignUp",
        {"ClientId": client_id, "Username": "ana", "Password": PASSWORD, "UserAttributes": attrs},
    )
    code = mailer.code()
    await admin(
        aws,
        "AdminDeleteUserAttributes",
        {"UserPoolId": pool_id, "Username": "ana", "UserAttributeNames": ["email"]},
    )
    out = await user_call(
        aws, "ConfirmSignUp", {"ClientId": client_id, "Username": "ana", "ConfirmationCode": code}
    )
    assert out.status_code == 200, out.text
    assert (await status_of(aws, pool_id, "ana"))["UserStatus"] == "CONFIRMED"
    assert await attribute(aws, pool_id, "ana", "email_verified") is None


async def test_resend_sends_a_new_code_and_the_old_one_stops_working(
    aws: Aws, mailer: FakeMail
) -> None:
    _, client_id = await pool_and_client(aws)
    attrs = [{"Name": "email", "Value": "ana@example.test"}]
    await user_call(
        aws,
        "SignUp",
        {"ClientId": client_id, "Username": "ana", "Password": PASSWORD, "UserAttributes": attrs},
    )
    first = mailer.code()
    resent = await user_call(
        aws, "ResendConfirmationCode", {"ClientId": client_id, "Username": "ana"}
    )
    assert resent.status_code == 200, resent.text
    assert resent.json()["CodeDeliveryDetails"]["Destination"] == "a***@e***"
    second = mailer.code()
    assert len(mailer.sent) == 2
    if first != second:
        stale = await user_call(
            aws,
            "ConfirmSignUp",
            {"ClientId": client_id, "Username": "ana", "ConfirmationCode": first},
        )
        refusal_of(stale, 400, "CodeMismatchException")
    done = await user_call(
        aws, "ConfirmSignUp", {"ClientId": client_id, "Username": "ana", "ConfirmationCode": second}
    )
    assert done.status_code == 200, done.text


async def test_resend_for_an_unknown_or_confirmed_name_is_refused_unless_hidden(
    aws: Aws,
) -> None:
    pool_id, client_id = await pool_and_client(aws)
    body = {"ClientId": client_id, "Username": "nobody"}
    refusal_of(await user_call(aws, "ResendConfirmationCode", body), 400, "UserNotFoundException")
    hiding = await hidden_client(aws, pool_id)
    blank = await user_call(aws, "ResendConfirmationCode", body | {"ClientId": hiding})
    assert blank.json()["CodeDeliveryDetails"]["Destination"] == ""
    await make_user(aws, pool_id, "ana")
    await admin(aws, "AdminConfirmSignUp", {"UserPoolId": pool_id, "Username": "ana"})
    done = await user_call(
        aws, "ResendConfirmationCode", {"ClientId": client_id, "Username": "ana"}
    )
    refusal_of(done, 400, "UserNotFoundException")
    blank_done = await user_call(
        aws, "ResendConfirmationCode", {"ClientId": hiding, "Username": "ana"}
    )
    assert blank_done.json()["CodeDeliveryDetails"]["Destination"] == ""


async def test_resend_for_a_user_with_no_email_is_refused_unless_hidden(aws: Aws) -> None:
    pool_id, client_id = await pool_and_client(aws)
    await user_call(aws, "SignUp", {"ClientId": client_id, "Username": "ana", "Password": PASSWORD})
    out = await user_call(aws, "ResendConfirmationCode", {"ClientId": client_id, "Username": "ana"})
    refusal_of(out, 400, "CodeDeliveryFailureException")
    hiding = await hidden_client(aws, pool_id)
    blank = await user_call(aws, "ResendConfirmationCode", {"ClientId": hiding, "Username": "ana"})
    assert blank.status_code == 200, blank.text
    assert blank.json()["CodeDeliveryDetails"]["Destination"] == ""


async def test_resend_in_a_hidden_pool_answers_blank_when_mail_is_off(aws: Aws) -> None:
    pool_id, _ = await pool_and_client(aws)
    hiding = await hidden_client(aws, pool_id)
    attrs = [{"Name": "email", "Value": "ana@example.test"}]
    await user_call(
        aws,
        "SignUp",
        {"ClientId": hiding, "Username": "ana", "Password": PASSWORD, "UserAttributes": attrs},
    )
    out = await user_call(aws, "ResendConfirmationCode", {"ClientId": hiding, "Username": "ana"})
    assert out.status_code == 200, out.text
    assert out.json()["CodeDeliveryDetails"] == {
        "Destination": "",
        "DeliveryMedium": "EMAIL",
        "AttributeName": "email",
    }


async def test_groups_hold_users_and_list_them_back(aws: Aws) -> None:
    pool_id, _ = await pool_and_client(aws)
    await make_user(aws, pool_id, "ana")
    await make_user(aws, pool_id, "bo")
    group = {"UserPoolId": pool_id, "GroupName": "staff"}
    assert (await admin(aws, "CreateGroup", group)).status_code == 200
    base = {"UserPoolId": pool_id, "Username": "ana", "GroupName": "staff"}
    missing = await admin(aws, "AdminAddUserToGroup", base | {"GroupName": "nope"})
    refusal_of(missing, 400, "ResourceNotFoundException")
    assert (await admin(aws, "AdminAddUserToGroup", base)).status_code == 200
    assert (await admin(aws, "AdminAddUserToGroup", base)).status_code == 200
    await admin(aws, "AdminAddUserToGroup", {**base, "Username": "bo"})
    groups = await admin(aws, "AdminListGroupsForUser", {"UserPoolId": pool_id, "Username": "ana"})
    assert [g["GroupName"] for g in groups.json()["Groups"]] == ["staff"]
    members = await admin(aws, "ListUsersInGroup", group | {"Limit": 1})
    assert [u["Username"] for u in members.json()["Users"]] == ["ana"]
    token = members.json()["NextToken"]
    rest = await admin(aws, "ListUsersInGroup", group | {"Limit": 1, "NextToken": token})
    assert [u["Username"] for u in rest.json()["Users"]] == ["bo"]
    assert "NextToken" not in rest.json()
    removed = await admin(aws, "AdminRemoveUserFromGroup", base)
    assert removed.status_code == 200, removed.text
    after = await admin(aws, "AdminListGroupsForUser", {"UserPoolId": pool_id, "Username": "ana"})
    assert after.json()["Groups"] == []
    unknown = await admin(aws, "AdminRemoveUserFromGroup", base | {"GroupName": "nope"})
    refusal_of(unknown, 400, "ResourceNotFoundException")


async def test_listing_group_members_needs_a_limit_and_a_known_group(aws: Aws) -> None:
    pool_id, _ = await pool_and_client(aws)
    await admin(aws, "CreateGroup", {"UserPoolId": pool_id, "GroupName": "staff"})
    no_limit = await admin(aws, "ListUsersInGroup", {"UserPoolId": pool_id, "GroupName": "staff"})
    refusal_of(no_limit, 400, "InvalidParameterException")
    unknown = await admin(
        aws, "ListUsersInGroup", {"UserPoolId": pool_id, "GroupName": "nope", "Limit": 1}
    )
    refusal_of(unknown, 400, "ResourceNotFoundException")


async def test_removing_a_user_from_a_group_they_are_not_in_is_quiet(aws: Aws) -> None:
    pool_id, _ = await pool_and_client(aws)
    await make_user(aws, pool_id, "ana")
    await admin(aws, "CreateGroup", {"UserPoolId": pool_id, "GroupName": "staff"})
    out = await admin(
        aws,
        "AdminRemoveUserFromGroup",
        {"UserPoolId": pool_id, "Username": "ana", "GroupName": "staff"},
    )
    assert out.status_code == 200, out.text
