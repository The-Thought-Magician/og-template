"""Oracle IAM users over the server: the list, the changes, the state and the capabilities, and the
delete that takes the user's keys, credentials and memberships with it."""

from collections.abc import AsyncIterator

import httpx
import pytest
from cryptography.hazmat.primitives.asymmetric import rsa
from fastapi import FastAPI

from app.cloud import auth, secret_store
from app.config import Settings
from app.models import CloudKey

from .identity_oracle_support import (
    TENANCY,
    Api,
    make_admin,
    make_key,
    make_user,
    path,
    public_pem,
    with_identity_on,
)
from .secrets_support import rsa_pair, store_key


@pytest.fixture
def cloud_settings(settings: Settings) -> Settings:
    return with_identity_on(settings)


@pytest.fixture
async def http(cloud: FastAPI) -> AsyncIterator[httpx.AsyncClient]:
    transport = httpx.ASGITransport(cloud)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        yield client


@pytest.fixture
async def admin(cloud: FastAPI, http: httpx.AsyncClient) -> Api:
    return await make_admin(cloud, http)


async def test_the_user_list_needs_the_tenancy_and_filters_by_name(admin: Api) -> None:
    missing = await admin.send("GET", path("users"))
    assert missing.status_code == 400 and missing.json()["code"] == "MissingParameter"
    other = await admin.send("GET", path("users"), query="compartmentId=ocid1.c.oc1..x")
    assert other.status_code == 400 and other.json()["code"] == "InvalidParameter"
    await make_user(admin, "app-ann")
    named = await admin.send("GET", path("users"), query=f"compartmentId={TENANCY}&name=app-ann")
    assert [row["name"] for row in named.json()] == ["app-ann"]
    none = await admin.send("GET", path("users"), query=f"compartmentId={TENANCY}&name=app-zed")
    assert none.status_code == 200 and none.json() == []


async def test_a_key_without_a_prefix_lists_no_user(
    cloud: FastAPI, http: httpx.AsyncClient, admin: Api
) -> None:
    await make_user(admin)
    bare = await make_key(cloud, http, 8201, None)
    listed = await bare.send("GET", path("users"), query=f"compartmentId={TENANCY}")
    assert listed.json() == []


async def test_a_user_needs_a_name_a_compartment_and_a_tenancy_compartment(admin: Api) -> None:
    no_name = await admin.send("POST", path("users"), {"compartmentId": TENANCY})
    assert no_name.status_code == 400 and no_name.json()["code"] == "MissingParameter"
    no_compartment = await admin.send("POST", path("users"), {"name": "app-x"})
    assert no_compartment.status_code == 400
    assert no_compartment.json()["code"] == "MissingParameter"


async def test_a_user_is_made_with_its_email_and_tags(admin: Api) -> None:
    made = await admin.send(
        "POST",
        path("users"),
        {
            "compartmentId": TENANCY,
            "name": "app-mia",
            "email": "mia@example.test",
            "freeformTags": {"team": "ops"},
        },
    )
    assert made.status_code == 200, made.text
    assert made.json()["email"] == "mia@example.test"
    assert made.json()["freeformTags"] == {"team": "ops"}
    bad = await admin.send(
        "POST", path("users"), {"compartmentId": TENANCY, "name": "app-bad", "email": "nope"}
    )
    assert bad.status_code == 400 and bad.json()["code"] == "InvalidParameter"


async def test_a_user_is_changed_field_by_field(admin: Api) -> None:
    user = await make_user(admin)
    item = path("users", user)
    changed = await admin.send(
        "PUT",
        item,
        {
            "description": "the analyst",
            "email": "ann@example.test",
            "dbUserName": "ANN_DB",
            "definedTags": {"Cost": {"center": "3"}},
        },
    )
    assert changed.status_code == 200, changed.text
    body = changed.json()
    assert body["description"] == "the analyst" and body["email"] == "ann@example.test"
    assert body["dbUserName"] == "ANN_DB"
    assert body["definedTags"] == {"Cost": {"center": "3"}}
    plain = await admin.send("PUT", item, {"description": "plain"})
    assert plain.json()["description"] == "plain"
    assert plain.json()["dbUserName"] == "ANN_DB"
    assert plain.json()["definedTags"] == {"Cost": {"center": "3"}}
    bad_email = await admin.send("PUT", item, {"email": "nope"})
    assert bad_email.status_code == 400
    bad_db = await admin.send("PUT", item, {"dbUserName": ""})
    assert bad_db.status_code == 400 and bad_db.json()["code"] == "MissingParameter"


async def test_a_user_outside_the_key_prefix_cannot_be_changed(
    cloud: FastAPI, http: httpx.AsyncClient, admin: Api
) -> None:
    user = await make_user(admin)
    ops = await make_key(cloud, http, 8202, "ops-")
    assert (await ops.send("PUT", path("users", user), {"description": "x"})).status_code == 404
    assert (await ops.send("DELETE", path("users", user))).status_code == 404


async def test_a_deleted_user_takes_its_keys_and_credentials_and_memberships(
    admin: Api, http: httpx.AsyncClient, cloud: FastAPI
) -> None:
    user = await make_user(admin)
    private, public = rsa_pair()
    uploaded = await admin.send("POST", path("users", user, "apiKeys"), {"key": public})
    assert uploaded.status_code == 200
    token = await admin.send("POST", path("users", user, "authTokens"), {})
    assert token.status_code == 200
    made = await admin.send("POST", path("groups"), {"compartmentId": TENANCY, "name": "app-crew"})
    await admin.send(
        "POST",
        path("userGroupMemberships"),
        {"userId": user, "groupId": made.json()["id"]},
    )
    gone = await admin.send("DELETE", path("users", user))
    assert gone.status_code == 204
    owner = Api(http, private, uploaded.json()["keyId"])
    assert (await owner.send("GET", path("users", user))).status_code == 401
    assert (await admin.send("GET", path("users", user))).status_code == 404
    async with cloud.state.sessions.begin() as session:
        assert await session.get(CloudKey, uploaded.json()["keyId"]) is None
    listed = await admin.send("GET", path("userGroupMemberships"), query=f"compartmentId={TENANCY}")
    assert listed.json() == []


async def test_a_user_is_blocked_and_unblocked(admin: Api, http: httpx.AsyncClient) -> None:
    user = await make_user(admin)
    private, public = rsa_pair()
    uploaded = await admin.send("POST", path("users", user, "apiKeys"), {"key": public})
    owner = Api(http, private, uploaded.json()["keyId"])
    state = path("users", user, "state")
    blocked = await admin.send("PUT", state, {"blocked": True})
    assert blocked.status_code == 200 and blocked.json()["lifecycleState"] == "INACTIVE"
    assert (await owner.send("GET", path("users", user))).status_code == 401
    not_bool = await admin.send("PUT", state, {"blocked": "yes"})
    assert not_bool.status_code == 400 and not_bool.json()["code"] == "InvalidParameter"
    unblocked = await admin.send("PUT", state, {"blocked": False})
    assert unblocked.json()["lifecycleState"] == "ACTIVE"
    assert (await owner.send("GET", path("users", user))).status_code == 200


async def test_capabilities_are_set_one_by_one_and_only_the_named_ones_are_taken(
    admin: Api,
) -> None:
    user = await make_user(admin)
    item = path("users", user, "capabilities")
    set_one = await admin.send("PUT", item, {"canUseApiKeys": False})
    assert set_one.status_code == 200
    assert set_one.json()["capabilities"] == {"canUseApiKeys": False}
    set_two = await admin.send("PUT", item, {"canUseSmtpCredentials": True})
    assert set_two.json()["capabilities"] == {"canUseApiKeys": False, "canUseSmtpCredentials": True}
    unknown = await admin.send("PUT", item, {"canFly": True})
    assert unknown.status_code == 400 and unknown.json()["code"] == "InvalidParameter"
    not_bool = await admin.send("PUT", item, {"canUseApiKeys": "no"})
    assert not_bool.status_code == 400


async def test_a_key_whose_user_part_is_not_a_user_is_not_blocked(
    admin: Api, cloud: FastAPI
) -> None:
    await make_user(admin)
    private = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    other_key = f"{TENANCY}/ocid1.group.oc1..7/fingerprint-other"
    await store_key(
        cloud,
        id=other_key,
        cloud="oracle",
        public_key=public_pem(private),
        identity_prefix="app-",
    )
    caller = Api(admin.http, private, other_key)
    reply = await caller.send("GET", path("users"), query=f"compartmentId={TENANCY}")
    assert reply.status_code == 200


async def test_a_page_token_of_another_list_or_a_forged_offset_is_refused(
    admin: Api, cloud_settings: Settings
) -> None:
    await make_user(admin, "app-ann")
    await make_user(admin, "app-bob")
    listed = await admin.send("GET", path("users"), query=f"compartmentId={TENANCY}&limit=1")
    token = listed.headers["opc-next-page"]
    foreign = await admin.send(
        "GET", path("groups"), query=f"compartmentId={TENANCY}&limit=1&page={token}"
    )
    assert foreign.status_code == 400 and foreign.json()["code"] == "InvalidParameter"
    digest = secret_store.digest("users", [("compartmentId", TENANCY)])
    for offset in (-1, "first"):
        forged = secret_store.seal_page(
            auth.server_secret(cloud_settings), "oracle", digest, {"o": offset}
        )
        reply = await admin.send(
            "GET", path("users"), query=f"compartmentId={TENANCY}&page={forged}"
        )
        assert reply.status_code == 400 and reply.json()["code"] == "InvalidParameter"


async def test_a_body_that_is_too_large_or_not_an_object_is_refused(admin: Api) -> None:
    too_large = await admin.send("POST", path("users"), {"name": "app-" + "x" * 70_000})
    assert too_large.status_code == 400 and too_large.json()["code"] == "CannotParseRequest"
    not_object = await admin.send("POST", path("users"), ["app-ann"])
    assert not_object.status_code == 400 and not_object.json()["code"] == "CannotParseRequest"
