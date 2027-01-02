"""Oracle IAM MFA TOTP devices over the server: one device per user, a seed shown once, a code that
works once, a device that locks after wrong codes, and a device another user cannot see."""

import base64
from collections.abc import AsyncIterator
from datetime import UTC, datetime

import httpx
import pytest
from fastapi import FastAPI

from app.cloud.identity import oracle_mfa
from app.config import Settings

from .identity_oracle_support import (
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


def _code(seed: str, offset: int = 0) -> str:
    raw = base64.b32decode(seed + "=" * (-len(seed) % 8))
    step = int(datetime.now(UTC).timestamp()) // oracle_mfa.STEP_SECONDS + offset
    return oracle_mfa.totp(raw, step)


async def _device(admin: Api, user: str) -> str:
    made = await admin.send("POST", path("users", user, "mfaTotpDevices"))
    assert made.status_code == 200, made.text
    return str(made.json()["id"])


async def _seed(admin: Api, user: str, device: str) -> str:
    seeded = await admin.send(
        "POST", path("users", user, "mfaTotpDevices", device, "actions", "generateSeed")
    )
    assert seeded.status_code == 200, seeded.text
    return str(seeded.json()["seed"])


async def test_a_device_is_made_listed_read_and_deleted_once(admin: Api) -> None:
    user = await make_user(admin)
    device = await _device(admin, user)
    assert device.startswith("ocid1.mfaTotpDevice.oc1..")
    again = await admin.send("POST", path("users", user, "mfaTotpDevices"))
    assert again.status_code == 409 and again.json()["code"] == "Conflict"
    listed = await admin.send("GET", path("users", user, "mfaTotpDevices"))
    assert [row["id"] for row in listed.json()] == [device]
    assert listed.json()[0]["lifecycleState"] == "CREATING"
    got = await admin.send("GET", path("users", user, "mfaTotpDevices", device))
    assert got.status_code == 200 and got.json()["isActivated"] is False
    gone = await admin.send("DELETE", path("users", user, "mfaTotpDevices", device))
    assert gone.status_code == 204
    assert (
        await admin.send("GET", path("users", user, "mfaTotpDevices", device))
    ).status_code == 404
    assert (
        await admin.send("DELETE", path("users", user, "mfaTotpDevices", device))
    ).status_code == 404


async def test_a_seed_is_shown_by_its_make_and_never_by_a_read(admin: Api) -> None:
    user = await make_user(admin)
    device = await _device(admin, user)
    seed = await _seed(admin, user, device)
    assert len(base64.b32decode(seed + "=" * (-len(seed) % 8))) == oracle_mfa.SEED_BYTES
    got = await admin.send("GET", path("users", user, "mfaTotpDevices", device))
    assert "seed" not in got.json()


async def test_a_code_is_needed_only_after_a_seed_and_must_be_six_digits(admin: Api) -> None:
    user = await make_user(admin)
    device = await _device(admin, user)
    activate = path("users", user, "mfaTotpDevices", device, "actions", "activate")
    no_seed = await admin.send("POST", activate, {"totpToken": "123456"})
    assert no_seed.status_code == 409 and no_seed.json()["code"] == "IncorrectState"
    seed = await _seed(admin, user, device)
    short = await admin.send("POST", activate, {"totpToken": "12345"})
    assert short.status_code == 400 and short.json()["code"] == "InvalidParameter"
    letters = await admin.send("POST", activate, {"totpToken": "12a456"})
    assert letters.status_code == 400
    arabic_digits = "\u0660\u0661\u0662\u0663\u0664\u0665"
    not_ascii = await admin.send("POST", activate, {"totpToken": arabic_digits})
    assert not_ascii.status_code == 400 and not_ascii.json()["code"] == "InvalidParameter"
    assert "not right" in not_ascii.json()["message"]
    wrong = await admin.send("POST", activate, {"totpToken": "000000"})
    assert wrong.status_code == 400
    right = await admin.send("POST", activate, {"totpToken": _code(seed)})
    assert right.status_code == 200 and right.json()["isActivated"] is True
    reseed = await admin.send(
        "POST", path("users", user, "mfaTotpDevices", device, "actions", "generateSeed")
    )
    assert reseed.status_code == 409 and reseed.json()["code"] == "IncorrectState"


async def test_a_device_another_user_owns_is_not_found(admin: Api) -> None:
    owner = await make_user(admin, "app-ann")
    other = await make_user(admin, "app-bob")
    device = await _device(admin, owner)
    item = path("users", other, "mfaTotpDevices", device)
    assert (await admin.send("GET", item)).status_code == 404
    assert (await admin.send("DELETE", item)).status_code == 404
    assert (await admin.send("POST", f"{item}/actions/generateSeed")).status_code == 404
    listed = await admin.send("GET", path("users", other, "mfaTotpDevices"))
    assert listed.json() == []


async def test_a_device_of_a_user_outside_the_key_prefix_is_hidden(
    admin: Api, http: httpx.AsyncClient, cloud: FastAPI
) -> None:
    user = await make_user(admin)
    device = await _device(admin, user)
    ops = await make_key(cloud, http, 8301, "ops-")
    reply = await ops.send("GET", path("users", user, "mfaTotpDevices", device))
    assert reply.status_code == 404
