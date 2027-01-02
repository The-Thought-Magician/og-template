"""The Cognito groups of a user pool, the tags of pools and identity pools, and the MFA settings of
a user pool, over the server. Each test makes what it checks and reads it back through a call."""

from typing import Any

import pytest

from app.cloud.identity import amazon_refused as refused_by

from .conftest import Aws
from .test_identity_amazon_api import admin, aws, pool_and_client  # noqa: F401
from .test_identity_amazon_identity_cov import (  # noqa: F401
    admin_call,
    app_key,
    new_pool,
    refusal_of,
)
from .test_identity_amazon_users_cov import make_user


def user_pool_arn(pool_id: str) -> str:
    return f"arn:aws:cognito-idp:us-east-1:000000000000:userpool/{pool_id}"


def identity_pool_arn(pool_id: str) -> str:
    return f"arn:aws:cognito-identity:us-east-1:000000000000:identitypool/{pool_id}"


async def made_group(aws: Aws, pool_id: str, name: str, **more: Any) -> dict[str, Any]:
    made = await admin(aws, "CreateGroup", {"UserPoolId": pool_id, "GroupName": name} | more)
    assert made.status_code == 200, made.text
    return dict(made.json()["Group"])


# Groups.


async def test_a_group_is_read_back_with_the_settings_it_was_made_with(aws: Aws) -> None:
    pool_id, _ = await pool_and_client(aws)
    role = "arn:aws:iam::123456789012:role/staff"
    group = await made_group(aws, pool_id, "staff", Description="Team", RoleArn=role, Precedence=3)
    assert group["UserPoolId"] == pool_id
    assert (group["Description"], group["RoleArn"], group["Precedence"]) == ("Team", role, 3)
    read = await admin(aws, "GetGroup", {"UserPoolId": pool_id, "GroupName": "staff"})
    assert read.status_code == 200, read.text
    assert read.json()["Group"]["Description"] == "Team"
    assert read.json()["Group"]["Precedence"] == 3


async def test_a_group_made_with_only_a_name_has_none_of_the_other_settings(aws: Aws) -> None:
    pool_id, _ = await pool_and_client(aws)
    group = await made_group(aws, pool_id, "bare")
    assert group["GroupName"] == "bare"
    assert group["Description"] is None
    assert group["RoleArn"] is None
    assert group["Precedence"] is None


async def test_a_group_name_already_in_the_pool_is_refused(aws: Aws) -> None:
    pool_id, _ = await pool_and_client(aws)
    await made_group(aws, pool_id, "staff")
    again = await admin(aws, "CreateGroup", {"UserPoolId": pool_id, "GroupName": "staff"})
    message = refusal_of(again, 400, "GroupExistsException")
    assert message == "A group with that name already exists."


@pytest.mark.parametrize("precedence", [-1, 2**31, "1", True])
async def test_a_precedence_outside_the_range_or_not_a_whole_number_is_refused(
    aws: Aws, precedence: object
) -> None:
    pool_id, _ = await pool_and_client(aws)
    body = {"UserPoolId": pool_id, "GroupName": "x", "Precedence": precedence}
    out = await admin(aws, "CreateGroup", body)
    message = refusal_of(out, 400, "InvalidParameterException")
    assert message == "Precedence must be a whole number from 0 to 2147483647."


async def test_a_description_that_is_not_text_is_refused(aws: Aws) -> None:
    pool_id, _ = await pool_and_client(aws)
    body = {"UserPoolId": pool_id, "GroupName": "x", "Description": 5}
    out = await admin(aws, "CreateGroup", body)
    message = refusal_of(out, 400, "InvalidParameterException")
    assert message == "Description is required, as a text value."


async def test_an_unknown_group_is_reported_as_missing_when_read_or_changed(aws: Aws) -> None:
    pool_id, _ = await pool_and_client(aws)
    read = await admin(aws, "GetGroup", {"UserPoolId": pool_id, "GroupName": "nope"})
    message = refusal_of(read, 400, "ResourceNotFoundException")
    assert message == "Group nope does not exist."
    changed = await admin(
        aws, "UpdateGroup", {"UserPoolId": pool_id, "GroupName": "nope", "Precedence": 1}
    )
    refusal_of(changed, 400, "ResourceNotFoundException")


async def test_an_update_changes_the_settings_it_names_and_keeps_the_rest(aws: Aws) -> None:
    pool_id, _ = await pool_and_client(aws)
    await made_group(aws, pool_id, "staff", Description="Team", Precedence=3)
    body = {"UserPoolId": pool_id, "GroupName": "staff", "Precedence": 1}
    out = await admin(aws, "UpdateGroup", body)
    assert out.status_code == 200, out.text
    assert out.json()["Group"]["Precedence"] == 1
    read = await admin(aws, "GetGroup", {"UserPoolId": pool_id, "GroupName": "staff"})
    assert read.json()["Group"]["Description"] == "Team"
    assert read.json()["Group"]["Precedence"] == 1


async def test_a_deleted_group_takes_its_members_with_it(aws: Aws) -> None:
    pool_id, _ = await pool_and_client(aws)
    await make_user(aws, pool_id, "ana")
    await made_group(aws, pool_id, "staff")
    base = {"UserPoolId": pool_id, "Username": "ana", "GroupName": "staff"}
    assert (await admin(aws, "AdminAddUserToGroup", base)).status_code == 200
    gone = await admin(aws, "DeleteGroup", {"UserPoolId": pool_id, "GroupName": "staff"})
    assert gone.status_code == 200, gone.text
    missing = await admin(aws, "GetGroup", {"UserPoolId": pool_id, "GroupName": "staff"})
    refusal_of(missing, 400, "ResourceNotFoundException")
    await made_group(aws, pool_id, "staff")
    groups = await admin(aws, "AdminListGroupsForUser", {"UserPoolId": pool_id, "Username": "ana"})
    assert groups.json()["Groups"] == []


async def test_groups_are_listed_in_name_order_a_page_at_a_time(aws: Aws) -> None:
    pool_id, _ = await pool_and_client(aws)
    for name in ["b", "c", "a"]:
        await made_group(aws, pool_id, name)
    first = await admin(aws, "ListGroups", {"UserPoolId": pool_id, "Limit": 2})
    assert first.status_code == 200, first.text
    assert [g["GroupName"] for g in first.json()["Groups"]] == ["a", "b"]
    token = first.json()["NextToken"]
    second = await admin(aws, "ListGroups", {"UserPoolId": pool_id, "Limit": 2, "NextToken": token})
    assert second.status_code == 200, second.text
    assert [g["GroupName"] for g in second.json()["Groups"]] == ["c"]
    assert "NextToken" not in second.json()


async def test_listing_groups_without_a_limit_gives_them_all_up_to_sixty(aws: Aws) -> None:
    pool_id, _ = await pool_and_client(aws)
    await made_group(aws, pool_id, "only")
    out = await admin(aws, "ListGroups", {"UserPoolId": pool_id})
    assert out.status_code == 200, out.text
    assert [g["GroupName"] for g in out.json()["Groups"]] == ["only"]
    assert "NextToken" not in out.json()


async def test_a_group_list_limit_above_sixty_is_refused(aws: Aws) -> None:
    pool_id, _ = await pool_and_client(aws)
    out = await admin(aws, "ListGroups", {"UserPoolId": pool_id, "Limit": 61})
    message = refusal_of(out, 400, "InvalidParameterException")
    assert message == "Limit must be a whole number from 0 to 60."


async def test_a_list_token_from_another_list_or_a_made_up_one_is_refused(aws: Aws) -> None:
    pool_id, _ = await pool_and_client(aws)
    await made_group(aws, pool_id, "a")
    await made_group(aws, pool_id, "b")
    other = await admin(aws, "CreateUserPool", {"PoolName": "other-users"})
    other_id = other.json()["UserPool"]["Id"]
    first = await admin(aws, "ListGroups", {"UserPoolId": pool_id, "Limit": 1})
    token = first.json()["NextToken"]
    elsewhere = await admin(
        aws, "ListGroups", {"UserPoolId": other_id, "Limit": 1, "NextToken": token}
    )
    message = refusal_of(elsewhere, 400, "InvalidParameterException")
    assert message == "NextToken is not valid for this list."
    made_up = await admin(
        aws, "ListGroups", {"UserPoolId": pool_id, "Limit": 1, "NextToken": "not-a-token"}
    )
    assert refusal_of(made_up, 400, "InvalidParameterException") == "NextToken is not valid."


# Tags.


async def test_tags_on_a_user_pool_are_listed_and_untagged_keys_are_gone(aws: Aws) -> None:
    pool_id, _ = await pool_and_client(aws)
    arn = user_pool_arn(pool_id)
    tagged = await admin(
        aws, "TagResource", {"ResourceArn": arn, "Tags": {"env": "prod", "team": "a"}}
    )
    assert tagged.status_code == 200, tagged.text
    listed = await admin(aws, "ListTagsForResource", {"ResourceArn": arn})
    assert listed.json() == {"Tags": {"env": "prod", "team": "a"}}
    untagged = await admin(aws, "UntagResource", {"ResourceArn": arn, "TagKeys": ["team"]})
    assert untagged.status_code == 200, untagged.text
    after = await admin(aws, "ListTagsForResource", {"ResourceArn": arn})
    assert after.json() == {"Tags": {"env": "prod"}}


async def test_tags_on_an_identity_pool_are_kept_apart_from_a_user_pools(aws: Aws) -> None:
    identity_id = await new_pool(aws)
    pool_id, _ = await pool_and_client(aws)
    arn = identity_pool_arn(identity_id)
    tagged = await admin_call(aws, "TagResource", {"ResourceArn": arn, "Tags": {"app": "web"}})
    assert tagged.status_code == 200, tagged.text
    listed = await admin_call(aws, "ListTagsForResource", {"ResourceArn": arn})
    assert listed.json() == {"Tags": {"app": "web"}}
    user_tags = await admin(aws, "ListTagsForResource", {"ResourceArn": user_pool_arn(pool_id)})
    assert user_tags.json() == {"Tags": {}}


async def test_a_resource_may_not_hold_more_than_fifty_tags_and_none_are_added(aws: Aws) -> None:
    pool_id, _ = await pool_and_client(aws)
    arn = user_pool_arn(pool_id)
    too_many = {f"k{i}": "v" for i in range(51)}
    out = await admin(aws, "TagResource", {"ResourceArn": arn, "Tags": too_many})
    message = refusal_of(out, 400, "InvalidParameterException")
    assert message == "A resource may hold at most 50 tags."
    listed = await admin(aws, "ListTagsForResource", {"ResourceArn": arn})
    assert listed.json() == {"Tags": {}}


async def test_tags_of_a_pool_another_key_made_are_reported_as_missing(
    aws: Aws, app_key: Aws
) -> None:
    pool_id, _ = await pool_and_client(aws)
    identity_id = await new_pool(aws)
    user_out = await admin(
        app_key, "TagResource", {"ResourceArn": user_pool_arn(pool_id), "Tags": {}}
    )
    assert refusal_of(user_out, 400, "ResourceNotFoundException") == (
        f"User pool {pool_id} does not exist."
    )
    identity_out = await admin_call(
        app_key, "TagResource", {"ResourceArn": identity_pool_arn(identity_id), "Tags": {}}
    )
    assert refusal_of(identity_out, 400, "ResourceNotFoundException") == (
        f"Identity pool {identity_id} does not exist."
    )


async def test_an_identity_pool_that_is_not_there_is_reported_as_missing(aws: Aws) -> None:
    arn = identity_pool_arn("nope")
    out = await admin_call(aws, "ListTagsForResource", {"ResourceArn": arn})
    message = refusal_of(out, 400, "ResourceNotFoundException")
    assert message == "Identity pool nope does not exist."


async def test_an_arn_of_something_that_is_not_a_pool_is_refused(aws: Aws) -> None:
    out = await admin(aws, "ListTagsForResource", {"ResourceArn": "arn:aws:s3:::bucket"})
    message = refusal_of(out, 400, "ResourceNotFoundException")
    assert message == "Resource arn:aws:s3:::bucket does not exist."


# MFA settings of a user pool.


async def test_a_new_pool_has_no_mfa_and_no_software_token(aws: Aws) -> None:
    pool_id, _ = await pool_and_client(aws)
    out = await admin(aws, "GetUserPoolMfaConfig", {"UserPoolId": pool_id})
    assert out.status_code == 200, out.text
    assert out.json() == {
        "MfaConfiguration": "OFF",
        "SoftwareTokenMfaConfiguration": {"Enabled": False},
    }


async def test_a_set_call_changes_only_the_mfa_settings_it_names(aws: Aws) -> None:
    pool_id, _ = await pool_and_client(aws)
    soft = {"UserPoolId": pool_id, "SoftwareTokenMfaConfiguration": {"Enabled": True}}
    on = await admin(aws, "SetUserPoolMfaConfig", soft)
    assert on.status_code == 200, on.text
    assert on.json() == {
        "MfaConfiguration": "OFF",
        "SoftwareTokenMfaConfiguration": {"Enabled": True},
    }
    mode = await admin(
        aws, "SetUserPoolMfaConfig", {"UserPoolId": pool_id, "MfaConfiguration": "OPTIONAL"}
    )
    assert mode.status_code == 200, mode.text
    assert mode.json() == {
        "MfaConfiguration": "OPTIONAL",
        "SoftwareTokenMfaConfiguration": {"Enabled": True},
    }
    read = await admin(aws, "GetUserPoolMfaConfig", {"UserPoolId": pool_id})
    assert read.json() == mode.json()
    described = await admin(aws, "DescribeUserPool", {"UserPoolId": pool_id})
    assert described.json()["UserPool"]["MfaConfiguration"] == "OPTIONAL"


@pytest.mark.parametrize(
    ("setting", "reason"),
    [
        ("SmsMfaConfiguration", refused_by.SMS),
        ("EmailMfaConfiguration", refused_by.EMAIL_OTP),
        ("WebAuthnConfiguration", refused_by.WEBAUTHN),
    ],
)
async def test_a_second_factor_this_machine_does_not_run_is_refused_with_its_reason(
    aws: Aws, setting: str, reason: str
) -> None:
    pool_id, _ = await pool_and_client(aws)
    out = await admin(
        aws, "SetUserPoolMfaConfig", {"UserPoolId": pool_id, setting: {"Enabled": True}}
    )
    assert refusal_of(out, 400, "OperationNotEnabledException") == reason


@pytest.mark.parametrize(
    ("mode", "message"),
    [
        ("MAYBE", "MfaConfiguration must be OFF, ON or OPTIONAL."),
        (5, "MfaConfiguration must be text."),
    ],
)
async def test_an_mfa_mode_that_is_not_off_on_or_optional_is_refused(
    aws: Aws, mode: object, message: str
) -> None:
    pool_id, _ = await pool_and_client(aws)
    out = await admin(
        aws, "SetUserPoolMfaConfig", {"UserPoolId": pool_id, "MfaConfiguration": mode}
    )
    assert refusal_of(out, 400, "InvalidParameterException") == message


@pytest.mark.parametrize("software", ["yes", {"Enabled": "yes"}, {}])
async def test_a_software_token_setting_without_a_true_or_false_enabled_is_refused(
    aws: Aws, software: object
) -> None:
    pool_id, _ = await pool_and_client(aws)
    body = {"UserPoolId": pool_id, "SoftwareTokenMfaConfiguration": software}
    out = await admin(aws, "SetUserPoolMfaConfig", body)
    message = refusal_of(out, 400, "InvalidParameterException")
    assert message == "SoftwareTokenMfaConfiguration needs a true or false Enabled."


async def test_the_mfa_settings_of_an_unknown_pool_are_reported_as_missing(aws: Aws) -> None:
    out = await admin(aws, "GetUserPoolMfaConfig", {"UserPoolId": "us-east-1_nope"})
    message = refusal_of(out, 400, "ResourceNotFoundException")
    assert message == "User pool us-east-1_nope does not exist."
