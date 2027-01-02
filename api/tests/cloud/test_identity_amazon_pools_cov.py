"""The Cognito user pools a key makes: what a pool may be given, how it is changed and deleted, and
which pools a key lists. Each test makes pools over the server and checks what comes back."""

import httpx
import pytest

from app.cloud.identity import amazon_refused as refused_by

from .conftest import Aws
from .test_identity_amazon_api import admin, aws, pool_and_client  # noqa: F401
from .test_identity_amazon_identity_cov import app_key, one_pool_allowed  # noqa: F401


def refusal_of(out: httpx.Response, status: int, code: str) -> str:
    assert out.status_code == status, out.text
    assert out.json()["__type"] == code
    return str(out.json()["message"])


async def made_pool(aws: Aws, name: str, **more: object) -> str:
    made = await admin(aws, "CreateUserPool", {"PoolName": name} | more)
    assert made.status_code == 200, made.text
    return str(made.json()["UserPool"]["Id"])


async def read_pool(aws: Aws, pool_id: str) -> dict[str, object]:
    read = await admin(aws, "DescribeUserPool", {"UserPoolId": pool_id})
    assert read.status_code == 200, read.text
    return dict(read.json()["UserPool"])


# What a pool may be given at creation.


async def test_a_setting_the_pool_does_not_have_is_named_and_refused(aws: Aws) -> None:
    out = await admin(aws, "CreateUserPool", {"PoolName": "x", "Bogus": "1"})
    message = refusal_of(out, 400, "InvalidParameterException")
    assert message == "Bogus is not a setting of this call."


async def test_text_messages_cannot_be_turned_on_for_a_pool(aws: Aws) -> None:
    body = {"PoolName": "x", "SmsConfiguration": {"SnsCallerArn": "arn:aws:iam::1:role/sms"}}
    out = await admin(aws, "CreateUserPool", body)
    assert refusal_of(out, 400, "OperationNotEnabledException") == refused_by.SMS


async def test_advanced_security_checks_are_refused_unless_they_are_off(aws: Aws) -> None:
    on = {"PoolName": "x", "UserPoolAddOns": {"AdvancedSecurityMode": "AUDIT"}}
    out = await admin(aws, "CreateUserPool", on)
    assert refusal_of(out, 400, "OperationNotEnabledException") == refused_by.RISK
    off = {"PoolName": "y", "UserPoolAddOns": {"AdvancedSecurityMode": "OFF"}}
    assert (await admin(aws, "CreateUserPool", off)).status_code == 200


@pytest.mark.parametrize(
    ("setting", "reason"),
    [
        ("DcrConfiguration", refused_by.DCR),
        ("KeyConfiguration", refused_by.KEYS),
        ("IssuerConfiguration", refused_by.ISSUER),
        ("AcrConfiguration", refused_by.ACR),
        ("UserPoolTier", refused_by.TIERS),
        ("DeviceConfiguration", refused_by.DEVICES),
    ],
)
async def test_a_pool_setting_this_machine_does_not_run_is_refused_with_its_reason(
    aws: Aws, setting: str, reason: str
) -> None:
    out = await admin(aws, "CreateUserPool", {"PoolName": "x", setting: {"Enabled": True}})
    assert refusal_of(out, 400, "OperationNotEnabledException") == reason


async def test_a_phone_number_verification_is_refused_as_text_messages(aws: Aws) -> None:
    body = {"PoolName": "x", "AutoVerifiedAttributes": ["phone_number"]}
    out = await admin(aws, "CreateUserPool", body)
    assert refusal_of(out, 400, "OperationNotEnabledException") == refused_by.SMS


async def test_an_mfa_mode_is_off_on_or_optional_and_nothing_else(aws: Aws) -> None:
    out = await admin(aws, "CreateUserPool", {"PoolName": "x", "MfaConfiguration": "MAYBE"})
    message = refusal_of(out, 400, "InvalidParameterException")
    assert message == "MfaConfiguration must be OFF, ON or OPTIONAL."


async def test_deletion_protection_is_active_or_inactive_and_nothing_else(aws: Aws) -> None:
    out = await admin(aws, "CreateUserPool", {"PoolName": "x", "DeletionProtection": "MAYBE"})
    message = refusal_of(out, 400, "InvalidParameterException")
    assert message == "DeletionProtection must be ACTIVE or INACTIVE."


@pytest.mark.parametrize(
    ("name", "value", "message"),
    [
        ("AutoVerifiedAttributes", "email", "AutoVerifiedAttributes must be a list."),
        ("UsernameAttributes", ["name"], "UsernameAttributes can only hold email on this machine."),
        ("Policies", "strict", "Policies must be a structure."),
    ],
)
async def test_a_pool_value_of_the_wrong_shape_is_refused_and_names_the_setting(
    aws: Aws, name: str, value: object, message: str
) -> None:
    out = await admin(aws, "CreateUserPool", {"PoolName": "x", name: value})
    assert refusal_of(out, 400, "InvalidParameterException") == message


async def test_a_pool_made_with_a_schema_reads_it_back_as_schema_attributes(aws: Aws) -> None:
    schema = [{"Name": "nickname", "AttributeDataType": "String", "Mutable": True}]
    pool_id = await made_pool(aws, "schema-pool", Schema=schema)
    pool = await read_pool(aws, pool_id)
    assert pool["SchemaAttributes"] == schema
    assert "Schema" not in pool


async def test_a_key_may_not_make_a_user_pool_outside_its_name_prefix(app_key: Aws) -> None:
    out = await admin(app_key, "CreateUserPool", {"PoolName": "other"})
    message = refusal_of(out, 400, "InvalidParameterException")
    assert message == "This key may not make a user pool with that name."


async def test_a_key_may_make_only_as_many_user_pools_as_its_limit_allows(
    aws: Aws, one_pool_allowed: None
) -> None:
    await made_pool(aws, "first")
    out = await admin(aws, "CreateUserPool", {"PoolName": "second"})
    message = refusal_of(out, 400, "LimitExceededException")
    assert message == "This key has made as many user pools as it may."


# Changing a pool.


async def test_an_update_changes_the_name_and_the_settings_it_gives(aws: Aws) -> None:
    pool_id, _ = await pool_and_client(aws)
    body = {"UserPoolId": pool_id, "PoolName": "renamed", "MfaConfiguration": "OPTIONAL"}
    out = await admin(aws, "UpdateUserPool", body)
    assert out.status_code == 200, out.text
    read = await read_pool(aws, pool_id)
    assert read["Name"] == "renamed"
    assert read["MfaConfiguration"] == "OPTIONAL"


async def test_an_update_without_a_name_keeps_the_name(aws: Aws) -> None:
    pool_id, _ = await pool_and_client(aws)
    body = {"UserPoolId": pool_id, "DeletionProtection": "INACTIVE"}
    assert (await admin(aws, "UpdateUserPool", body)).status_code == 200
    read = await read_pool(aws, pool_id)
    assert read["Name"] == "app-users"
    assert read["DeletionProtection"] == "INACTIVE"


async def test_an_update_to_a_name_the_key_may_not_use_is_refused_and_changes_nothing(
    app_key: Aws,
) -> None:
    pool_id = await made_pool(app_key, "app-one")
    body = {"UserPoolId": pool_id, "PoolName": "other"}
    out = await admin(app_key, "UpdateUserPool", body)
    message = refusal_of(out, 400, "InvalidParameterException")
    assert message == "This key may not name a user pool that way."
    assert (await read_pool(app_key, pool_id))["Name"] == "app-one"


@pytest.mark.parametrize(
    ("setting", "code", "message"),
    [
        (
            {"LambdaConfig": {"PreSignUp": "arn:aws:lambda:x"}},
            "InvalidParameterException",
            refused_by.TRIGGERS,
        ),
        ({"Bogus": "1"}, "InvalidParameterException", "Bogus is not a setting of this call."),
        (
            {"MfaConfiguration": "MAYBE"},
            "InvalidParameterException",
            "MfaConfiguration must be OFF, ON or OPTIONAL.",
        ),
        (
            {"SmsConfiguration": {"SnsCallerArn": "arn:aws:iam::1:role/sms"}},
            "OperationNotEnabledException",
            refused_by.SMS,
        ),
    ],
)
async def test_an_update_with_a_setting_this_machine_refuses_changes_nothing(
    aws: Aws, setting: dict[str, object], code: str, message: str
) -> None:
    pool_id, _ = await pool_and_client(aws)
    out = await admin(aws, "UpdateUserPool", {"UserPoolId": pool_id} | setting)
    assert refusal_of(out, 400, code) == message
    assert (await read_pool(aws, pool_id))["Name"] == "app-users"


# Deleting a pool.


async def test_a_pool_with_deletion_protection_is_kept_until_it_is_turned_off(aws: Aws) -> None:
    pool_id = await made_pool(aws, "guarded", DeletionProtection="ACTIVE")
    out = await admin(aws, "DeleteUserPool", {"UserPoolId": pool_id})
    message = refusal_of(out, 400, "InvalidParameterException")
    assert message == "Deletion protection is on for this user pool; turn it off first."
    off = await admin(
        aws, "UpdateUserPool", {"UserPoolId": pool_id, "DeletionProtection": "INACTIVE"}
    )
    assert off.status_code == 200, off.text
    gone = await admin(aws, "DeleteUserPool", {"UserPoolId": pool_id})
    assert gone.status_code == 200, gone.text
    missing = await admin(aws, "DescribeUserPool", {"UserPoolId": pool_id})
    assert (
        refusal_of(missing, 400, "ResourceNotFoundException")
        == f"User pool {pool_id} does not exist."
    )


# Listing the pools a key made.


async def test_a_page_of_user_pools_shows_each_pool_and_a_token_for_the_rest(aws: Aws) -> None:
    made = [await made_pool(aws, f"pool-{i}") for i in range(3)]
    first = await admin(aws, "ListUserPools", {"MaxResults": 2})
    assert first.status_code == 200, first.text
    page = first.json()["UserPools"]
    assert len(page) == 2
    assert set(page[0]) == {"Id", "Name", "Status", "CreationDate", "LastModifiedDate"}
    assert page[0]["Status"] == "Enabled"
    second = await admin(
        aws, "ListUserPools", {"MaxResults": 2, "NextToken": first.json()["NextToken"]}
    )
    assert second.status_code == 200, second.text
    assert "NextToken" not in second.json()
    listed = [p["Id"] for p in page + second.json()["UserPools"]]
    assert sorted(listed) == sorted(made)


async def test_a_key_lists_the_user_pools_it_made_and_no_others(aws: Aws, app_key: Aws) -> None:
    mine = await made_pool(app_key, "app-one")
    await made_pool(aws, "other")
    seen = await admin(app_key, "ListUserPools", {"MaxResults": 10})
    assert seen.status_code == 200, seen.text
    assert [p["Id"] for p in seen.json()["UserPools"]] == [mine]


async def test_a_key_with_no_identity_prefix_lists_no_user_pools(aws: Aws, nothing: Aws) -> None:
    await made_pool(aws, "guests")
    out = await admin(nothing, "ListUserPools", {"MaxResults": 10})
    assert out.status_code == 200, out.text
    assert out.json() == {"UserPools": []}
