"""ListGroups takes a Limit from 0 to 60, as the docs say. A limit of 0 gives no groups, and no
token, since a token would only ask for the same empty page again."""

from .conftest import Aws
from .test_identity_amazon_api import admin, aws, pool_and_client  # noqa: F401
from .test_identity_amazon_groups_cov import made_group


async def test_a_limit_of_zero_gives_no_groups_and_no_token(aws: Aws) -> None:
    pool_id, _ = await pool_and_client(aws)
    await made_group(aws, pool_id, "first")
    await made_group(aws, pool_id, "second")
    out = await admin(aws, "ListGroups", {"UserPoolId": pool_id, "Limit": 0})
    assert out.status_code == 200, out.text
    assert out.json()["Groups"] == []
    assert "NextToken" not in out.json()


async def test_a_limit_of_sixty_is_the_most_a_page_gives(aws: Aws) -> None:
    pool_id, _ = await pool_and_client(aws)
    await made_group(aws, pool_id, "only")
    out = await admin(aws, "ListGroups", {"UserPoolId": pool_id, "Limit": 60})
    assert out.status_code == 200, out.text
    assert [g["GroupName"] for g in out.json()["Groups"]] == ["only"]


async def test_a_negative_group_list_limit_is_refused(aws: Aws) -> None:
    pool_id, _ = await pool_and_client(aws)
    out = await admin(aws, "ListGroups", {"UserPoolId": pool_id, "Limit": -1})
    assert out.status_code == 400, out.text
    assert out.json()["message"] == "Limit must be a whole number from 0 to 60."
