"""UpdateUserPool sets each setting that it does not send to its default, as the docs say, so a
setting stays only when the call sends it again. A value is checked as the call sends it, not
against the value the pool held before."""

from .conftest import Aws
from .test_identity_amazon_api import admin, aws  # noqa: F401
from .test_identity_amazon_pools_cov import made_pool, read_pool, refusal_of


async def test_a_setting_the_update_does_not_send_goes_back_to_its_default(aws: Aws) -> None:
    pool_id = await made_pool(aws, "app-users", MfaConfiguration="OPTIONAL")
    out = await admin(
        aws, "UpdateUserPool", {"UserPoolId": pool_id, "DeletionProtection": "INACTIVE"}
    )
    assert out.status_code == 200, out.text
    read = await read_pool(aws, pool_id)
    assert "MfaConfiguration" not in read
    mfa = await admin(aws, "GetUserPoolMfaConfig", {"UserPoolId": pool_id})
    assert mfa.json()["MfaConfiguration"] == "OFF"


async def test_a_setting_the_update_sends_again_is_kept(aws: Aws) -> None:
    pool_id = await made_pool(aws, "app-users", MfaConfiguration="OPTIONAL")
    out = await admin(
        aws, "UpdateUserPool", {"UserPoolId": pool_id, "MfaConfiguration": "OPTIONAL"}
    )
    assert out.status_code == 200, out.text
    assert (await read_pool(aws, pool_id))["MfaConfiguration"] == "OPTIONAL"


async def test_an_update_refuses_a_mode_the_pool_did_not_hold(aws: Aws) -> None:
    pool_id = await made_pool(aws, "app-users", MfaConfiguration="OPTIONAL")
    out = await admin(
        aws, "UpdateUserPool", {"UserPoolId": pool_id, "MfaConfiguration": "SOMETIMES"}
    )
    message = refusal_of(out, 400, "InvalidParameterException")
    assert message == "MfaConfiguration must be OFF, ON or OPTIONAL."
    assert (await read_pool(aws, pool_id))["MfaConfiguration"] == "OPTIONAL"


async def test_what_is_chosen_at_creation_stays_through_an_update(aws: Aws) -> None:
    pool_id = await made_pool(aws, "app-users", UsernameAttributes=["email"])
    out = await admin(
        aws, "UpdateUserPool", {"UserPoolId": pool_id, "MfaConfiguration": "OPTIONAL"}
    )
    assert out.status_code == 200, out.text
    assert (await read_pool(aws, pool_id))["UsernameAttributes"] == ["email"]
