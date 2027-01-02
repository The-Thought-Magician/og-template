"""Oracle IAM calls over the server, signed the way the official client signs them. The service is
switched on for this module; every key is made in the test and no cloud is called."""

import base64
from collections.abc import AsyncIterator
from datetime import UTC, datetime
from typing import Any

import httpx
import pytest
from fastapi import FastAPI

from app.cloud.identity import oracle_mfa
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
    signed,
    with_identity_on,
)
from .secrets_support import rsa_pair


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


async def test_a_user_is_made_read_and_listed(admin: Api) -> None:
    user = await make_user(admin)
    got = await admin.send("GET", path("users", user))
    assert got.status_code == 200 and got.json()["name"] == "app-ann"
    listed = await admin.send("GET", path("users"), query=f"compartmentId={TENANCY}")
    assert [row["name"] for row in listed.json()] == ["app-ann"]


async def test_an_unknown_user_answers_as_the_cloud_hides_it(admin: Api) -> None:
    reply = await admin.send("GET", path("users", "ocid1.user.oc1..999"))
    assert reply.status_code == 404
    assert reply.json()["code"] == "NotAuthorizedOrNotFound"


async def test_a_name_outside_the_key_prefix_is_refused(admin: Api) -> None:
    reply = await admin.send("POST", path("users"), {"compartmentId": TENANCY, "name": "other"})
    assert reply.status_code == 403


async def test_a_compartment_other_than_the_tenancy_is_refused(admin: Api) -> None:
    reply = await admin.send(
        "POST", path("users"), {"compartmentId": "ocid1.compartment.oc1..x", "name": "app-x"}
    )
    assert reply.status_code == 400


async def test_a_duplicate_name_is_a_conflict(admin: Api) -> None:
    await make_user(admin)
    reply = await admin.send("POST", path("users"), {"compartmentId": TENANCY, "name": "app-ann"})
    assert reply.status_code == 409


async def test_an_uploaded_api_key_signs_calls_for_its_user(
    admin: Api, cloud: FastAPI, http: httpx.AsyncClient
) -> None:
    user = await make_user(admin)
    private, _ = rsa_pair()
    reply = await admin.send("POST", path("users", user, "apiKeys"), {"key": public_pem(private)})
    assert reply.status_code == 200, reply.text
    fingerprint = reply.json()["fingerprint"]
    key_id = f"{TENANCY}/{user}/{fingerprint}"
    async with cloud.state.sessions.begin() as session:
        assert await session.get(CloudKey, key_id) is not None
    own = Api(http, private, key_id)
    listed = await own.send("GET", path("users"), query=f"compartmentId={TENANCY}")
    assert listed.status_code == 200


async def test_a_blocked_user_is_refused_with_its_own_key(
    admin: Api, http: httpx.AsyncClient
) -> None:
    user = await make_user(admin)
    private, _ = rsa_pair()
    reply = await admin.send("POST", path("users", user, "apiKeys"), {"key": public_pem(private)})
    own = Api(http, private, f"{TENANCY}/{user}/{reply.json()['fingerprint']}")
    blocked = await admin.send("PUT", path("users", user, "state"), {"blocked": True})
    assert blocked.status_code == 200
    refused = await own.send("GET", path("users", user))
    assert refused.status_code == 401


async def test_groups_and_memberships_page_through_a_list(admin: Api) -> None:
    for name in ("app-a", "app-b", "app-c"):
        made = await admin.send("POST", path("groups"), {"compartmentId": TENANCY, "name": name})
        assert made.status_code == 200
    first = await admin.send("GET", path("groups"), query=f"compartmentId={TENANCY}&limit=2")
    assert len(first.json()) == 2
    token = first.headers["opc-next-page"]
    second = await admin.send(
        "GET", path("groups"), query=f"compartmentId={TENANCY}&limit=2&page={token}"
    )
    assert [row["name"] for row in second.json()] == ["app-c"]


async def test_a_user_joins_a_group_once(admin: Api) -> None:
    user = await make_user(admin)
    made = await admin.send("POST", path("groups"), {"compartmentId": TENANCY, "name": "app-g"})
    group = made.json()["id"]
    joined = await admin.send(
        "POST", path("userGroupMemberships"), {"userId": user, "groupId": group}
    )
    assert joined.status_code == 200
    again = await admin.send(
        "POST", path("userGroupMemberships"), {"userId": user, "groupId": group}
    )
    assert again.status_code == 409


async def test_a_policy_line_is_checked_before_it_is_kept(admin: Api) -> None:
    good = "Allow group app-g to manage buckets in tenancy"
    made = await admin.send(
        "POST",
        path("policies"),
        {"compartmentId": TENANCY, "name": "app-p", "statements": [good]},
    )
    assert made.status_code == 200
    bad = await admin.send(
        "POST",
        path("policies"),
        {"compartmentId": TENANCY, "name": "app-q", "statements": ["Grant nothing"]},
    )
    assert bad.status_code == 400


async def test_a_wrong_code_counts_and_a_locked_device_refuses_the_right_one(admin: Api) -> None:
    user = await make_user(admin)
    device = (await admin.send("POST", path("users", user, "mfaTotpDevices"))).json()["id"]
    seed_reply = await admin.send(
        "POST", path("users", user, "mfaTotpDevices", device, "actions", "generateSeed")
    )
    seed = seed_reply.json()["seed"]
    for _ in range(3):
        wrong = await admin.send(
            "POST",
            path("users", user, "mfaTotpDevices", device, "actions", "activate"),
            {"totpToken": "000001"},
        )
        assert wrong.status_code in (400, 429)
    locked = await admin.send(
        "POST",
        path("users", user, "mfaTotpDevices", device, "actions", "activate"),
        {"totpToken": _code(seed, 0)},
    )
    assert locked.status_code == 429


def _code(seed: str, offset: int) -> str:
    """The code of the current step plus `offset`, from the seed the cloud showed."""
    raw = base64.b32decode(seed + "=" * (-len(seed) % 8))
    step = int(datetime.now(UTC).timestamp()) // 30 + offset
    return oracle_mfa.totp(raw, step)


async def test_a_right_code_activates_the_device(admin: Api) -> None:
    user = await make_user(admin)
    device = (await admin.send("POST", path("users", user, "mfaTotpDevices"))).json()["id"]
    seed = (
        await admin.send(
            "POST", path("users", user, "mfaTotpDevices", device, "actions", "generateSeed")
        )
    ).json()["seed"]
    activated = await admin.send(
        "POST",
        path("users", user, "mfaTotpDevices", device, "actions", "activate"),
        {"totpToken": _code(seed, 0)},
    )
    assert activated.status_code == 200
    assert activated.json()["isActivated"] is True


async def test_a_method_the_path_does_not_take_is_refused(admin: Api) -> None:
    reply = await admin.send("PATCH", path("users"))
    assert reply.status_code == 405


async def test_the_pages_of_the_tokens_hold_no_secret(admin: Api) -> None:
    user = await make_user(admin)
    made: Any = (
        await admin.send("POST", path("users", user, "authTokens"), {"description": "x"})
    ).json()
    assert len(made["token"]) > 20
    listed = await admin.send("GET", path("users", user, "authTokens"))
    assert "token" not in listed.json()[0]
    assert datetime.fromisoformat(made["timeExpires"]) > datetime.now(UTC)


async def test_a_membership_of_a_group_outside_the_key_prefix_is_hidden(
    cloud: FastAPI, http: httpx.AsyncClient
) -> None:
    wide = await make_key(cloud, http, 9001, "a-")
    narrow = await make_key(cloud, http, 9002, "a-u")
    user = await make_user(wide, "a-u1")
    group = (
        await wide.send("POST", path("groups"), {"compartmentId": TENANCY, "name": "a-g"})
    ).json()["id"]
    joined = await wide.send(
        "POST", path("userGroupMemberships"), {"userId": user, "groupId": group}
    )
    membership = joined.json()["id"]
    # The narrow key sees the user (its prefix is `a-u`) but not the group (`a-g`).
    got = await narrow.send("GET", path("userGroupMemberships", membership))
    assert got.status_code == 404 and got.json()["code"] == "NotAuthorizedOrNotFound"
    gone = await narrow.send("DELETE", path("userGroupMemberships", membership))
    assert gone.status_code == 404
    still = await wide.send("GET", path("userGroupMemberships", membership))
    assert still.status_code == 200
    listed = await narrow.send(
        "GET", path("userGroupMemberships"), query=f"compartmentId={TENANCY}"
    )
    assert listed.json() == []


async def test_a_credential_list_pages_through_its_rows(admin: Api) -> None:
    user = await make_user(admin)
    for text in ("one", "two", "three"):
        made = await admin.send(
            "POST", path("users", user, "smtpCredentials"), {"description": text}
        )
        assert made.status_code == 200, made.text
    first = await admin.send("GET", path("users", user, "smtpCredentials"), query="limit=2")
    assert len(first.json()) == 2
    token = first.headers["opc-next-page"]
    second = await admin.send(
        "GET", path("users", user, "smtpCredentials"), query=f"limit=2&page={token}"
    )
    assert len(second.json()) == 1 and "opc-next-page" not in second.headers
    assert "password" not in first.text + second.text
    zero = await admin.send("GET", path("users", user, "smtpCredentials"), query="limit=0")
    assert zero.status_code == 400


async def test_an_encoded_slash_in_a_path_names_no_operation(admin: Api) -> None:
    user = await make_user(admin)
    reply = await admin.send("PUT", path("users", f"{user}%2Fstate"), {"description": "x"})
    assert reply.status_code == 404 and reply.json()["code"] == "NotFound"


@pytest.mark.parametrize("raw", [b"[" * 20000 + b"]" * 20000, b'{"name": '], ids=["deep", "cut"])
async def test_a_deeply_nested_or_cut_body_is_refused_as_not_json(
    http: httpx.AsyncClient, admin: Api, raw: bytes
) -> None:
    target = path("users")
    sent = signed(admin.private, admin.key, "POST", target, raw)
    reply = await http.request("POST", target, content=raw, headers=sent)
    assert reply.status_code == 400 and reply.json()["code"] == "CannotParseRequest"
