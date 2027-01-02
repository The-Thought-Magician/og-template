"""Oracle IAM policies over the server: a policy's lines are checked and kept, never run, a policy
lives in the tenancy only, and a key sees only the policies whose names carry its prefix."""

from collections.abc import AsyncIterator
from datetime import UTC, datetime
from typing import Any

import httpx
import pytest
from fastapi import FastAPI

from app.config import Settings

from .identity_oracle_support import (
    TENANCY,
    Api,
    make_admin,
    make_key,
    path,
    with_identity_on,
)

GOOD = "Allow group app-g to manage buckets in tenancy"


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


async def make_policy(admin: Api, name: str = "app-p", **extra: Any) -> Any:
    body = {"compartmentId": TENANCY, "name": name, "statements": [GOOD]} | extra
    reply = await admin.send("POST", path("policies"), body)
    assert reply.status_code == 200, reply.text
    return reply.json()


async def test_a_policy_is_made_read_and_listed(admin: Api) -> None:
    made = await make_policy(
        admin,
        description="Buckets",
        freeformTags={"team": "ops"},
        definedTags={"Cost": {"center": "7"}},
        versionDate="2026-01-02T03:04:05Z",
    )
    assert made["id"].startswith("ocid1.policy.oc1..")
    assert made["statements"] == [GOOD]
    assert made["freeformTags"] == {"team": "ops"}
    assert made["definedTags"] == {"Cost": {"center": "7"}}
    assert datetime.fromisoformat(made["versionDate"]) == datetime(2026, 1, 2, 3, 4, 5, tzinfo=UTC)
    got = await admin.send("GET", path("policies", made["id"]))
    assert got.status_code == 200 and got.json()["name"] == "app-p"
    listed = await admin.send("GET", path("policies"), query=f"compartmentId={TENANCY}")
    assert [row["id"] for row in listed.json()] == [made["id"]]


async def test_policies_page_through_a_list_and_filter_by_name(admin: Api) -> None:
    await make_policy(admin, "app-a")
    await make_policy(admin, "app-b")
    first = await admin.send("GET", path("policies"), query=f"compartmentId={TENANCY}&limit=1")
    assert [row["name"] for row in first.json()] == ["app-a"]
    token = first.headers["opc-next-page"]
    second = await admin.send(
        "GET", path("policies"), query=f"compartmentId={TENANCY}&limit=1&page={token}"
    )
    assert [row["name"] for row in second.json()] == ["app-b"]
    assert "opc-next-page" not in second.headers
    named = await admin.send("GET", path("policies"), query=f"compartmentId={TENANCY}&name=app-b")
    assert [row["name"] for row in named.json()] == ["app-b"]


async def test_a_list_needs_a_compartment_and_it_must_be_the_tenancy(admin: Api) -> None:
    missing = await admin.send("GET", path("policies"))
    assert missing.status_code == 400 and missing.json()["code"] == "MissingParameter"
    other = await admin.send("GET", path("policies"), query="compartmentId=ocid1.c.oc1..x")
    assert other.status_code == 400 and other.json()["code"] == "InvalidParameter"


async def test_a_key_without_a_prefix_lists_no_policy(
    cloud: FastAPI, http: httpx.AsyncClient, admin: Api
) -> None:
    await make_policy(admin)
    bare = await make_key(cloud, http, 8001, None)
    listed = await bare.send("GET", path("policies"), query=f"compartmentId={TENANCY}")
    assert listed.status_code == 200 and listed.json() == []


async def test_a_policy_needs_a_name_a_compartment_and_a_new_name(admin: Api) -> None:
    no_name = await admin.send(
        "POST", path("policies"), {"compartmentId": TENANCY, "statements": [GOOD]}
    )
    assert no_name.status_code == 400 and no_name.json()["code"] == "MissingParameter"
    no_compartment = await admin.send(
        "POST", path("policies"), {"name": "app-x", "statements": [GOOD]}
    )
    assert no_compartment.status_code == 400
    assert no_compartment.json()["code"] == "MissingParameter"
    other = await admin.send(
        "POST",
        path("policies"),
        {"compartmentId": "ocid1.c.oc1..x", "name": "app-x", "statements": [GOOD]},
    )
    assert other.status_code == 400 and other.json()["code"] == "InvalidParameter"
    await make_policy(admin, "app-dup")
    again = await admin.send(
        "POST",
        path("policies"),
        {"compartmentId": TENANCY, "name": "app-dup", "statements": [GOOD]},
    )
    assert again.status_code == 409 and again.json()["code"] == "Conflict"


async def test_a_policy_outside_the_key_prefix_is_refused(admin: Api) -> None:
    reply = await admin.send(
        "POST",
        path("policies"),
        {"compartmentId": TENANCY, "name": "other", "statements": [GOOD]},
    )
    assert reply.status_code == 403


async def test_a_policy_time_must_be_a_time_with_a_zone(admin: Api) -> None:
    reply = await admin.send(
        "POST",
        path("policies"),
        {
            "compartmentId": TENANCY,
            "name": "app-t",
            "statements": [GOOD],
            "versionDate": "2026-01-02T03:04:05",
        },
    )
    assert reply.status_code == 400 and reply.json()["code"] == "InvalidParameter"


async def test_a_hidden_policy_answers_as_missing_to_another_key(
    cloud: FastAPI, http: httpx.AsyncClient, admin: Api
) -> None:
    made = await make_policy(admin)
    ops = await make_key(cloud, http, 8002, "ops-")
    policy = path("policies", made["id"])
    got = await ops.send("GET", policy)
    assert got.status_code == 404 and got.json()["code"] == "NotAuthorizedOrNotFound"
    put = await ops.send("PUT", policy, {"description": "mine"})
    assert put.status_code == 404
    gone = await ops.send("DELETE", policy)
    assert gone.status_code == 404
    listed = await ops.send("GET", path("policies"), query=f"compartmentId={TENANCY}")
    assert listed.json() == []


async def test_a_policy_id_of_another_kind_is_not_found(admin: Api) -> None:
    reply = await admin.send("GET", path("policies", "ocid1.user.oc1..1"))
    assert reply.status_code == 404 and reply.json()["code"] == "NotAuthorizedOrNotFound"


async def test_a_policy_is_updated_field_by_field(admin: Api) -> None:
    made = await make_policy(admin)
    policy = path("policies", made["id"])
    reply = await admin.send(
        "PUT",
        policy,
        {
            "description": "Buckets only",
            "statements": [GOOD, "Allow group app-h to read buckets in tenancy"],
            "versionDate": "2026-03-04T05:06:07+01:00",
            "definedTags": {"Cost": {"center": "9"}},
        },
    )
    assert reply.status_code == 200, reply.text
    updated = reply.json()
    assert updated["description"] == "Buckets only"
    assert len(updated["statements"]) == 2
    assert updated["definedTags"] == {"Cost": {"center": "9"}}
    assert updated["freeformTags"] == {}
    assert datetime.fromisoformat(updated["versionDate"]) == datetime(
        2026, 3, 4, 4, 6, 7, tzinfo=UTC
    )


async def test_an_update_with_no_known_field_keeps_the_policy(admin: Api) -> None:
    made = await make_policy(admin, description="kept")
    reply = await admin.send("PUT", path("policies", made["id"]), {})
    assert reply.status_code == 200 and reply.json()["description"] == "kept"
    assert reply.json()["statements"] == [GOOD]


async def test_an_update_checks_its_lines(admin: Api) -> None:
    made = await make_policy(admin)
    reply = await admin.send("PUT", path("policies", made["id"]), {"statements": ["Grant nothing"]})
    assert reply.status_code == 400 and reply.json()["code"] == "InvalidParameter"
    after = await admin.send("GET", path("policies", made["id"]))
    assert after.json()["statements"] == [GOOD]


async def test_a_policy_is_deleted_once(admin: Api) -> None:
    made = await make_policy(admin)
    policy = path("policies", made["id"])
    deleted = await admin.send("DELETE", policy)
    assert deleted.status_code == 204
    again = await admin.send("DELETE", policy)
    assert again.status_code == 404
    got = await admin.send("GET", policy)
    assert got.status_code == 404
