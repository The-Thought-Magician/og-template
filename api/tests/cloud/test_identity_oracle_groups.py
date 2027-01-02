"""Oracle IAM groups, and the memberships that put a user in a group, over the server. A membership
is one row per user and group, and it is shown only when its user and its group are both in the
key's prefix and tenancy."""

from collections.abc import AsyncIterator

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy.exc import IntegrityError

from app.cloud.identity import oracle_groups
from app.cloud.identity.tables_oracle import OciMembership
from app.config import Settings

from .identity_oracle_support import (
    TENANCY,
    Api,
    make_admin,
    make_key,
    make_user,
    path,
    with_identity_on,
)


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


async def make_group(admin: Api, name: str = "app-ops", **extra: object) -> str:
    body = {"compartmentId": TENANCY, "name": name} | extra
    reply = await admin.send("POST", path("groups"), body)
    assert reply.status_code == 200, reply.text
    return str(reply.json()["id"])


async def join(admin: Api, user: str, group: str) -> httpx.Response:
    return await admin.send(
        "POST", path("userGroupMemberships"), {"userId": user, "groupId": group}
    )


async def test_a_group_is_made_read_changed_and_deleted_with_its_memberships(
    admin: Api,
) -> None:
    user = await make_user(admin)
    made = await admin.send(
        "POST",
        path("groups"),
        {
            "compartmentId": TENANCY,
            "name": "app-ops",
            "description": "ops",
            "freeformTags": {"a": "b"},
        },
    )
    assert made.status_code == 200, made.text
    group = made.json()
    assert group["id"].startswith("ocid1.group.oc1..") and group["freeformTags"] == {"a": "b"}
    item = path("groups", group["id"])
    got = await admin.send("GET", item)
    assert got.status_code == 200 and got.json()["name"] == "app-ops"
    described = await admin.send("PUT", item, {"description": "ops team"})
    assert described.json()["description"] == "ops team"
    assert described.json()["freeformTags"] == {"a": "b"}
    tagged = await admin.send("PUT", item, {"definedTags": {"Cost": {"center": "1"}}})
    assert tagged.json()["definedTags"] == {"Cost": {"center": "1"}}
    assert tagged.json()["freeformTags"] == {}
    kept = await admin.send("PUT", item, {})
    assert kept.status_code == 200 and kept.json()["description"] == "ops team"
    joined = await join(admin, user, group["id"])
    assert joined.status_code == 200, joined.text
    gone = await admin.send("DELETE", item)
    assert gone.status_code == 204
    assert (await admin.send("GET", item)).status_code == 404
    membership = await admin.send("GET", path("userGroupMemberships", joined.json()["id"]))
    assert membership.status_code == 404


async def test_groups_list_needs_the_tenancy_and_pages_and_filters_by_name(admin: Api) -> None:
    missing = await admin.send("GET", path("groups"))
    assert missing.status_code == 400 and missing.json()["code"] == "MissingParameter"
    other = await admin.send("GET", path("groups"), query="compartmentId=ocid1.c.oc1..x")
    assert other.status_code == 400 and other.json()["code"] == "InvalidParameter"
    await make_group(admin, "app-a")
    await make_group(admin, "app-b")
    first = await admin.send("GET", path("groups"), query=f"compartmentId={TENANCY}&limit=1")
    assert [row["name"] for row in first.json()] == ["app-a"]
    second = await admin.send(
        "GET",
        path("groups"),
        query=f"compartmentId={TENANCY}&limit=1&page={first.headers['opc-next-page']}",
    )
    assert [row["name"] for row in second.json()] == ["app-b"]
    named = await admin.send("GET", path("groups"), query=f"compartmentId={TENANCY}&name=app-b")
    assert [row["name"] for row in named.json()] == ["app-b"]
    none = await admin.send("GET", path("groups"), query=f"compartmentId={TENANCY}&name=app-z")
    assert none.json() == []


async def test_a_key_without_a_prefix_lists_no_group_or_membership(
    cloud: FastAPI, http: httpx.AsyncClient, admin: Api
) -> None:
    await make_group(admin)
    bare = await make_key(cloud, http, 8101, None)
    groups = await bare.send("GET", path("groups"), query=f"compartmentId={TENANCY}")
    assert groups.json() == []
    memberships = await bare.send(
        "GET", path("userGroupMemberships"), query=f"compartmentId={TENANCY}"
    )
    assert memberships.json() == []


async def test_a_group_needs_a_name_a_compartment_and_a_new_name(admin: Api) -> None:
    no_name = await admin.send("POST", path("groups"), {"compartmentId": TENANCY})
    assert no_name.status_code == 400 and no_name.json()["code"] == "MissingParameter"
    outside = await admin.send("POST", path("groups"), {"compartmentId": TENANCY, "name": "other"})
    assert outside.status_code == 403
    no_compartment = await admin.send("POST", path("groups"), {"name": "app-x"})
    assert no_compartment.status_code == 400
    assert no_compartment.json()["code"] == "MissingParameter"
    other = await admin.send(
        "POST", path("groups"), {"compartmentId": "ocid1.c.oc1..x", "name": "app-x"}
    )
    assert other.status_code == 400 and other.json()["code"] == "InvalidParameter"
    await make_group(admin, "app-dup")
    again = await admin.send("POST", path("groups"), {"compartmentId": TENANCY, "name": "app-dup"})
    assert again.status_code == 409 and again.json()["code"] == "Conflict"


async def test_a_group_outside_the_key_prefix_is_hidden(
    cloud: FastAPI, http: httpx.AsyncClient, admin: Api
) -> None:
    group = await make_group(admin)
    ops = await make_key(cloud, http, 8102, "ops-")
    item = path("groups", group)
    assert (await ops.send("GET", item)).status_code == 404
    assert (await ops.send("PUT", item, {"description": "x"})).status_code == 404
    assert (await ops.send("DELETE", item)).status_code == 404
    listed = await ops.send("GET", path("groups"), query=f"compartmentId={TENANCY}")
    assert listed.json() == []


async def test_a_user_joins_a_group_once_and_leaves_it(admin: Api) -> None:
    user = await make_user(admin)
    group = await make_group(admin)
    missing_user = await admin.send("POST", path("userGroupMemberships"), {"groupId": group})
    assert missing_user.status_code == 400 and missing_user.json()["code"] == "MissingParameter"
    missing_group = await admin.send("POST", path("userGroupMemberships"), {"userId": user})
    assert missing_group.status_code == 400
    joined = await join(admin, user, group)
    assert joined.status_code == 200
    membership = joined.json()
    assert membership["id"].startswith("ocid1.usergroupmembership.oc1..")
    assert membership["userId"] == user and membership["groupId"] == group
    got = await admin.send("GET", path("userGroupMemberships", membership["id"]))
    assert got.json()["groupId"] == group
    again = await join(admin, user, group)
    assert again.status_code == 409 and again.json()["code"] == "Conflict"
    left = await admin.send("DELETE", path("userGroupMemberships", membership["id"]))
    assert left.status_code == 204
    assert (
        await admin.send("DELETE", path("userGroupMemberships", membership["id"]))
    ).status_code == 404


async def test_a_membership_that_loses_a_race_is_a_conflict(
    admin: Api, monkeypatch: pytest.MonkeyPatch
) -> None:
    user = await make_user(admin)
    group = await make_group(admin)

    async def lost(*_: object) -> None:
        raise IntegrityError("insert", {}, Exception("duplicate key"))

    monkeypatch.setattr(oracle_groups, "saved", lost)
    reply = await join(admin, user, group)
    assert reply.status_code == 409 and reply.json()["code"] == "Conflict"


async def test_memberships_list_pages_and_filter_by_user_or_group(admin: Api) -> None:
    first_user = await make_user(admin, "app-ann")
    second_user = await make_user(admin, "app-bob")
    group = await make_group(admin, "app-team")
    other_group = await make_group(admin, "app-other")
    await join(admin, first_user, group)
    await join(admin, second_user, group)
    await join(admin, first_user, other_group)
    page = await admin.send(
        "GET", path("userGroupMemberships"), query=f"compartmentId={TENANCY}&limit=2"
    )
    assert len(page.json()) == 2 and "opc-next-page" in page.headers
    rest = await admin.send(
        "GET",
        path("userGroupMemberships"),
        query=f"compartmentId={TENANCY}&limit=2&page={page.headers['opc-next-page']}",
    )
    assert len(rest.json()) == 1
    by_user = await admin.send(
        "GET", path("userGroupMemberships"), query=f"compartmentId={TENANCY}&userId={first_user}"
    )
    assert {row["groupId"] for row in by_user.json()} == {group, other_group}
    by_group = await admin.send(
        "GET", path("userGroupMemberships"), query=f"compartmentId={TENANCY}&groupId={group}"
    )
    assert len(by_group.json()) == 2
    missing = await admin.send("GET", path("userGroupMemberships"))
    assert missing.json()["code"] == "MissingParameter"
    other = await admin.send(
        "GET", path("userGroupMemberships"), query="compartmentId=ocid1.c.oc1..x"
    )
    assert other.json()["code"] == "InvalidParameter"


async def test_a_membership_is_hidden_when_its_user_or_group_is_outside_the_prefix(
    cloud: FastAPI, http: httpx.AsyncClient, admin: Api
) -> None:
    wide = await make_key(cloud, http, 8103, "")
    hidden_user = await wide.send(
        "POST", path("users"), {"compartmentId": TENANCY, "name": "ops-x"}
    )
    group = await make_group(admin, "app-g")
    outside_user = await join(wide, str(hidden_user.json()["id"]), group)
    assert outside_user.status_code == 200, outside_user.text
    by_admin = await admin.send("GET", path("userGroupMemberships", outside_user.json()["id"]))
    assert by_admin.status_code == 404

    user = await make_user(admin, "app-ann")
    hidden_group = await wide.send(
        "POST", path("groups"), {"compartmentId": TENANCY, "name": "ops-g"}
    )
    outside_group = await join(wide, user, str(hidden_group.json()["id"]))
    assert outside_group.status_code == 200, outside_group.text
    by_admin = await admin.send("GET", path("userGroupMemberships", outside_group.json()["id"]))
    assert by_admin.status_code == 404


async def test_a_membership_of_another_tenancy_is_hidden(admin: Api, cloud: FastAPI) -> None:
    user = await make_user(admin)
    group = await make_group(admin)
    async with cloud.state.sessions.begin() as session:
        row = OciMembership(
            tenancy="ocid1.tenancy.oc1..other",
            user_id=int(user.rpartition("..")[2]),
            group_id=int(group.rpartition("..")[2]),
        )
        session.add(row)
        await session.flush()
        membership_id = row.id
    reply = await admin.send(
        "GET", path("userGroupMemberships", f"ocid1.usergroupmembership.oc1..{membership_id}")
    )
    assert reply.status_code == 404 and reply.json()["code"] == "NotAuthorizedOrNotFound"
