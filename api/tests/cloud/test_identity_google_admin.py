"""Identity Platform's admin calls over REST: make, look up, list, change and remove accounts in
bulk, the links of codes for the admin to send, the project's configuration and its password policy.
Each refusal is read as the cloud's `CODE : sentence`."""

from collections.abc import AsyncIterator

import httpx
import pytest
from cryptography.hazmat.primitives.asymmetric import rsa
from fastapi import FastAPI

from app.cloud.identity import google_admin

from .identity_google_support import (
    PASSWORD,
    PROJECT,
    admin_headers,
    message,
    project_key,
    service_key,
    turn_on,
)

ACCOUNTS = f"/v1/projects/{PROJECT}/accounts"
CONFIG = f"/v2/projects/{PROJECT}/config"


@pytest.fixture
def signing() -> rsa.RSAPrivateKey:
    return service_key()


@pytest.fixture
async def web(cloud: FastAPI, monkeypatch: pytest.MonkeyPatch) -> AsyncIterator[httpx.AsyncClient]:
    turn_on(monkeypatch)
    transport = httpx.ASGITransport(cloud)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        yield client


@pytest.fixture
async def admin(cloud: FastAPI, signing: rsa.RSAPrivateKey) -> dict[str, str]:
    return await admin_headers(cloud, signing)


@pytest.fixture
async def api_key(web: httpx.AsyncClient, admin: dict[str, str]) -> str:
    return await project_key(web, admin)


async def make(
    web: httpx.AsyncClient, admin: dict[str, str], body: dict[str, object]
) -> httpx.Response:
    return await web.post(ACCOUNTS, headers=admin, json=body)


async def fetch(web: httpx.AsyncClient, admin: dict[str, str], local_id: str) -> dict[str, object]:
    found = await web.post(f"{ACCOUNTS}:lookup", headers=admin, json={"localId": [local_id]})
    assert found.status_code == 200, found.text
    return dict(found.json()["users"][0])


async def test_an_account_is_made_with_its_fields_and_found_by_each_identifier(
    web: httpx.AsyncClient, api_key: str, admin: dict[str, str]
) -> None:
    del api_key
    made = await make(
        web,
        admin,
        {
            "localId": "ada",
            "email": "Ada@Example.test",
            "password": PASSWORD,
            "displayName": "Ada",
            "photoUrl": "https://example.test/ada.png",
            "phoneNumber": "+15550001",
            "emailVerified": True,
            "disabled": False,
        },
    )
    assert made.status_code == 200, made.text
    by_email = await web.post(
        f"{ACCOUNTS}:lookup", headers=admin, json={"email": ["ADA@example.test"]}
    )
    user = by_email.json()["users"][0]
    assert user["localId"] == "ada" and user["email"] == "ada@example.test"
    assert user["emailVerified"] is True and user["displayName"] == "Ada"
    assert user["phoneNumber"] == "+15550001" and "passwordHash" not in user
    by_phone = await web.post(
        f"{ACCOUNTS}:lookup", headers=admin, json={"phoneNumber": ["+15550001"]}
    )
    assert [row["localId"] for row in by_phone.json()["users"]] == ["ada"]
    doubled = await web.post(f"{ACCOUNTS}:lookup", headers=admin, json={"localId": ["ada", "ada"]})
    assert len(doubled.json()["users"]) == 1
    missing_mail = await web.post(
        f"{ACCOUNTS}:lookup",
        headers=admin,
        json={"email": ["nobody@example.test"], "phoneNumber": ["+15559999"]},
    )
    assert missing_mail.json() == {"kind": "identitytoolkit#GetAccountInfoResponse"}
    unknown = await web.post(f"{ACCOUNTS}:lookup", headers=admin, json={"localId": ["nobody"]})
    assert unknown.status_code == 200 and "users" not in unknown.json()


async def test_an_account_without_an_id_gets_a_new_one(
    web: httpx.AsyncClient, api_key: str, admin: dict[str, str]
) -> None:
    del api_key
    made = await make(web, admin, {"email": "nameless@example.test"})
    assert made.status_code == 200
    assert len(made.json()["localId"]) == 28


async def test_an_account_that_clashes_or_is_badly_formed_is_refused(
    web: httpx.AsyncClient, api_key: str, admin: dict[str, str]
) -> None:
    del api_key
    await make(
        web, admin, {"localId": "ada", "email": "ada@example.test", "phoneNumber": "+15550001"}
    )
    cases = [
        ({"localId": "ada"}, "DUPLICATE_LOCAL_ID"),
        ({"localId": "bo", "email": "ADA@example.test"}, "EMAIL_EXISTS"),
        ({"localId": "bo", "phoneNumber": "+15550001"}, "PHONE_NUMBER_EXISTS"),
        ({"localId": "bo", "phoneNumber": "0155"}, "INVALID_PHONE_NUMBER"),
        ({"localId": "a b"}, "INVALID_LOCAL_ID"),
        ({"localId": "bo", "email": "not-an-email"}, "INVALID_EMAIL"),
        ({"localId": "bo", "password": "abc"}, "WEAK_PASSWORD"),
        ({"localId": "bo", "password": "x" * 4097}, "INVALID_ARGUMENT"),
        ({"localId": "bo", "displayName": 7}, "INVALID_ARGUMENT"),
        ({"localId": "bo", "emailVerified": "yes"}, "INVALID_ARGUMENT"),
    ]
    for body, code in cases:
        refused = await make(web, admin, body)
        assert refused.status_code == 400, body
        assert message(refused).startswith(code), (body, message(refused))


async def test_a_clash_found_only_when_saving_is_still_refused(
    web: httpx.AsyncClient,
    api_key: str,
    admin: dict[str, str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    del api_key

    async def free(*_: object) -> None:
        return None

    await make(web, admin, {"localId": "ada"})
    monkeypatch.setattr(google_admin, "_check_free", free)
    refused = await make(web, admin, {"localId": "ada"})
    assert refused.status_code == 400 and message(refused).startswith("DUPLICATE_LOCAL_ID")


async def test_a_batch_makes_what_it_can_and_names_each_failure(
    web: httpx.AsyncClient, api_key: str, admin: dict[str, str]
) -> None:
    del api_key
    batch = await web.post(
        f"{ACCOUNTS}:batchCreate",
        headers=admin,
        json={
            "users": [
                {"localId": "b1"},
                "not an object",
                {"localId": "b1"},
                {"localId": "b2", "email": "b2@example.test"},
            ]
        },
    )
    assert batch.status_code == 200, batch.text
    assert batch.json()["error"] == [
        {"index": 1, "message": "Each user must be an object."},
        {"index": 2, "message": "DUPLICATE_LOCAL_ID"},
    ]
    assert (await fetch(web, admin, "b2"))["email"] == "b2@example.test"
    clean = await web.post(f"{ACCOUNTS}:batchCreate", headers=admin, json={"users": []})
    assert clean.json() == {}
    imported = await web.post(
        f"{ACCOUNTS}:batchCreate",
        headers=admin,
        json={"users": [{"localId": "b3", "passwordHash": "abc"}]},
    )
    assert imported.status_code == 400
    assert message(imported).startswith("OPERATION_NOT_ALLOWED")


async def test_a_batch_delete_names_the_ids_it_cannot_remove(
    web: httpx.AsyncClient, api_key: str, admin: dict[str, str]
) -> None:
    del api_key
    await make(web, admin, {"localId": "d1"})
    deleted = await web.post(
        f"{ACCOUNTS}:batchDelete", headers=admin, json={"localIds": ["d1", 7, "ghost"]}
    )
    assert deleted.json()["errors"] == [
        {"index": 1, "message": "The user id must be a string."},
        {"index": 2, "message": "USER_NOT_FOUND"},
    ]
    clean = await web.post(f"{ACCOUNTS}:batchDelete", headers=admin, json={"localIds": []})
    assert clean.json() == {}


async def test_an_unknown_account_is_not_deleted_or_changed(
    web: httpx.AsyncClient, api_key: str, admin: dict[str, str]
) -> None:
    del api_key
    gone = await web.post(f"{ACCOUNTS}:delete", headers=admin, json={"localId": "ghost"})
    assert gone.status_code == 400 and message(gone).startswith("USER_NOT_FOUND")
    changed = await web.post(f"{ACCOUNTS}:update", headers=admin, json={"localId": "ghost"})
    assert changed.status_code == 400 and message(changed).startswith("USER_NOT_FOUND")


async def test_an_account_is_changed_field_by_field(
    web: httpx.AsyncClient, api_key: str, admin: dict[str, str]
) -> None:
    del api_key
    await make(
        web,
        admin,
        {
            "localId": "ada",
            "email": "ada@example.test",
            "phoneNumber": "+15550001",
            "emailVerified": True,
        },
    )
    await make(
        web, admin, {"localId": "bob", "email": "bob@example.test", "phoneNumber": "+15550002"}
    )
    update = f"{ACCOUNTS}:update"
    moved = await web.post(
        update, headers=admin, json={"localId": "ada", "email": "new@example.test"}
    )
    assert moved.status_code == 200 and moved.json()["localId"] == "ada"
    user = await fetch(web, admin, "ada")
    assert user["email"] == "new@example.test" and user["emailVerified"] is False
    taken = await web.post(
        update, headers=admin, json={"localId": "ada", "email": "bob@example.test"}
    )
    assert message(taken).startswith("EMAIL_EXISTS")
    phone_taken = await web.post(
        update, headers=admin, json={"localId": "ada", "phoneNumber": "+15550002"}
    )
    assert message(phone_taken).startswith("PHONE_NUMBER_EXISTS")
    await web.post(update, headers=admin, json={"localId": "ada", "phoneNumber": "+15550009"})
    assert (await fetch(web, admin, "ada"))["phoneNumber"] == "+15550009"
    await web.post(
        update,
        headers=admin,
        json={
            "localId": "ada",
            "password": "a brand new one",
            "displayName": "Ada L",
            "photoUrl": "https://example.test/new.png",
        },
    )
    renamed = await fetch(web, admin, "ada")
    assert renamed["displayName"] == "Ada L" and str(renamed["photoUrl"]).endswith("new.png")
    assert renamed["passwordUpdatedAt"]
    flagged = await web.post(
        update, headers=admin, json={"localId": "ada", "emailVerified": True, "disableUser": True}
    )
    assert flagged.status_code == 200
    flags = await fetch(web, admin, "ada")
    assert flags["emailVerified"] is True and flags["disabled"] is True
    assert (
        await web.post(update, headers=admin, json={"localId": "ada", "disableUser": "yes"})
    ).status_code == 400
    removed = await web.post(f"{ACCOUNTS}:delete", headers=admin, json={"localId": "bob"})
    assert removed.status_code == 200
    assert removed.json() == {"kind": "identitytoolkit#DeleteAccountResponse"}
    assert (
        "users"
        not in (
            await web.post(f"{ACCOUNTS}:lookup", headers=admin, json={"localId": ["bob"]})
        ).json()
    )


async def test_valid_since_and_custom_claims_are_checked(
    web: httpx.AsyncClient, api_key: str, admin: dict[str, str]
) -> None:
    del api_key
    await make(web, admin, {"localId": "ada"})
    update = f"{ACCOUNTS}:update"
    stamped = await web.post(
        update, headers=admin, json={"localId": "ada", "validSince": "1700000000"}
    )
    assert stamped.status_code == 200
    assert (await fetch(web, admin, "ada"))["validSince"] == "1700000000"
    as_number = await web.post(
        update, headers=admin, json={"localId": "ada", "validSince": 1700000001}
    )
    assert as_number.status_code == 200
    for bad in ("-1", True, "12x", ["1"]):
        refused = await web.post(update, headers=admin, json={"localId": "ada", "validSince": bad})
        assert message(refused).startswith("INVALID_ARGUMENT"), bad
    claims = await web.post(
        update, headers=admin, json={"localId": "ada", "customAttributes": '{"role": "reader"}'}
    )
    assert claims.status_code == 200
    custom = (await fetch(web, admin, "ada"))["customAttributes"]
    assert custom == '{"role": "reader"}'
    for raw, code in (
        ("[1]", "INVALID_CLAIMS"),
        ("{broken", "INVALID_CLAIMS"),
        ('{"a": "' + "x" * 1000 + '"}', "CLAIMS_TOO_LARGE"),
    ):
        refused = await web.post(
            update, headers=admin, json={"localId": "ada", "customAttributes": raw}
        )
        assert message(refused).startswith(code), raw


async def test_attributes_and_providers_are_removed_only_when_named(
    web: httpx.AsyncClient, api_key: str, admin: dict[str, str]
) -> None:
    del api_key
    await make(
        web,
        admin,
        {
            "localId": "ada",
            "email": "ada@example.test",
            "password": PASSWORD,
            "displayName": "Ada",
            "photoUrl": "https://example.test/ada.png",
            "phoneNumber": "+15550001",
        },
    )
    update = f"{ACCOUNTS}:update"
    unknown = await web.post(
        update, headers=admin, json={"localId": "ada", "deleteAttribute": ["NICKNAME"]}
    )
    assert message(unknown).startswith("INVALID_ARGUMENT")
    other_provider = await web.post(
        update, headers=admin, json={"localId": "ada", "deleteProvider": ["google.com"]}
    )
    assert message(other_provider).startswith("OPERATION_NOT_ALLOWED")
    cleared = await web.post(
        update,
        headers=admin,
        json={
            "localId": "ada",
            "deleteAttribute": ["DISPLAY_NAME", "PHOTO_URL", "PHONE_NUMBER"],
            "deleteProvider": ["password"],
        },
    )
    assert cleared.status_code == 200
    user = await fetch(web, admin, "ada")
    assert "displayName" not in user and "photoUrl" not in user and "phoneNumber" not in user
    assert "providerUserInfo" not in user
    sign_in = await web.post(
        "/v1/accounts:signInWithPassword",
        params={"key": "missing"},
        json={"email": "ada@example.test", "password": PASSWORD},
    )
    assert sign_in.status_code == 400


async def test_a_link_for_a_code_is_made_without_mail(
    web: httpx.AsyncClient, api_key: str, admin: dict[str, str]
) -> None:
    del api_key
    await make(web, admin, {"localId": "ada", "email": "ada@example.test"})
    link = f"{ACCOUNTS}:sendOobCode"
    reset = await web.post(
        link, headers=admin, json={"requestType": "PASSWORD_RESET", "email": "ada@example.test"}
    )
    assert reset.status_code == 200, reset.text
    assert reset.json()["email"] == "ada@example.test"
    assert reset.json()["oobLink"].startswith("http")
    signin = await web.post(
        link, headers=admin, json={"requestType": "EMAIL_SIGNIN", "email": "new@example.test"}
    )
    assert signin.status_code == 200
    moved = await web.post(
        link,
        headers=admin,
        json={
            "requestType": "VERIFY_AND_CHANGE_EMAIL",
            "email": "ada@example.test",
            "newEmail": "ada2@example.test",
        },
    )
    assert moved.status_code == 200
    bad_new = await web.post(
        link,
        headers=admin,
        json={
            "requestType": "VERIFY_AND_CHANGE_EMAIL",
            "email": "ada@example.test",
            "newEmail": "x",
        },
    )
    assert message(bad_new).startswith("INVALID_EMAIL")
    unknown = await web.post(
        link, headers=admin, json={"requestType": "VERIFY_EMAIL", "email": "ghost@example.test"}
    )
    assert message(unknown).startswith("EMAIL_NOT_FOUND")
    wrong_kind = await web.post(
        link, headers=admin, json={"requestType": "CHANGE_PHONE", "email": "ada@example.test"}
    )
    assert message(wrong_kind).startswith("INVALID_REQ_TYPE")
    no_email = await web.post(link, headers=admin, json={"requestType": "PASSWORD_RESET"})
    assert message(no_email).startswith("MISSING_EMAIL")


async def test_the_account_list_pages_and_refuses_a_bad_size_or_token(
    web: httpx.AsyncClient, api_key: str, admin: dict[str, str]
) -> None:
    del api_key
    for name in ("p-a", "p-b", "p-c"):
        await make(web, admin, {"localId": name})
    first = await web.get(f"{ACCOUNTS}:batchGet", headers=admin, params={"maxResults": "2"})
    assert [row["localId"] for row in first.json()["users"]] == ["p-a", "p-b"]
    second = await web.get(
        f"{ACCOUNTS}:batchGet",
        headers=admin,
        params={"maxResults": "2", "nextPageToken": first.json()["nextPageToken"]},
    )
    assert [row["localId"] for row in second.json()["users"]] == ["p-c"]
    assert "nextPageToken" not in second.json()
    for size in ("0", "1001", "ten"):
        refused = await web.get(f"{ACCOUNTS}:batchGet", headers=admin, params={"maxResults": size})
        assert message(refused).startswith("INVALID_MAX_RESULTS"), size
    bad_token = await web.get(
        f"{ACCOUNTS}:batchGet", headers=admin, params={"nextPageToken": "%%%not-a-token"}
    )
    assert message(bad_token).startswith("INVALID_PAGE_TOKEN")


async def test_a_lookup_takes_at_most_a_hundred_identifiers(
    web: httpx.AsyncClient, api_key: str, admin: dict[str, str]
) -> None:
    del api_key
    too_many = await web.post(
        f"{ACCOUNTS}:lookup",
        headers=admin,
        json={
            "localId": [str(n) for n in range(60)],
            "email": [f"m{n}@example.test" for n in range(60)],
        },
    )
    assert message(too_many).startswith("TOO_MANY_IDENTIFIERS")
    not_a_list = await web.post(f"{ACCOUNTS}:lookup", headers=admin, json={"localId": "ada"})
    assert message(not_a_list).startswith("INVALID_ARGUMENT")


async def test_the_project_config_is_read_and_changed_by_field(
    web: httpx.AsyncClient, api_key: str, admin: dict[str, str]
) -> None:
    del api_key
    read = await web.get(CONFIG, headers=admin)
    assert read.json()["name"] == f"projects/{PROJECT}/config"
    assert read.json()["apiKey"]
    changed = await web.patch(
        CONFIG,
        headers=admin,
        json={
            "authorizedDomains": ["example.test"],
            "autodeleteAnonymousUsers": True,
            "mfa": {"state": "ENABLED"},
            "signIn": {"email": {"enabled": True}},
            "passwordPolicyConfig": {"passwordPolicyEnforcementState": "OFF"},
        },
    )
    assert changed.status_code == 200, changed.text
    body = changed.json()
    assert body["authorizedDomains"] == ["example.test"]
    assert body["mfa"] == {"state": "ENABLED"} and body["autodeleteAnonymousUsers"] is True
    masked = await web.patch(
        CONFIG, headers=admin, params={"updateMask": "autodeleteAnonymousUsers"}, json={}
    )
    assert "autodeleteAnonymousUsers" not in masked.json()
    assert masked.json()["mfa"] == {"state": "ENABLED"}
    unbuilt = await web.patch(
        CONFIG, headers=admin, params={"updateMask": "blockingFunctions"}, json={}
    )
    assert message(unbuilt).startswith("OPERATION_NOT_ALLOWED")


@pytest.mark.parametrize(
    ("body", "code"),
    [
        ({"authorizedDomains": "example.test"}, "INVALID_ARGUMENT"),
        ({"authorizedDomains": [1]}, "INVALID_ARGUMENT"),
        ({"authorizedDomains": ["d.test"] * 101}, "INVALID_ARGUMENT"),
        ({"autodeleteAnonymousUsers": "yes"}, "INVALID_ARGUMENT"),
        ({"mfa": {"state": "MAYBE"}}, "INVALID_ARGUMENT"),
        ({"signIn": "email"}, "INVALID_ARGUMENT"),
    ],
)
async def test_a_config_value_with_the_wrong_shape_is_refused(
    web: httpx.AsyncClient,
    api_key: str,
    admin: dict[str, str],
    body: dict[str, object],
    code: str,
) -> None:
    del api_key
    refused = await web.patch(CONFIG, headers=admin, json=body)
    assert refused.status_code == 400
    assert message(refused).startswith(code)


async def test_the_password_policy_says_only_the_length_is_kept(
    web: httpx.AsyncClient, api_key: str
) -> None:
    policy = await web.get("/v2/passwordPolicy", params={"key": api_key})
    assert policy.status_code == 200, policy.text
    assert policy.json()["enforcementState"] == "OFF"
    assert policy.json()["customStrengthOptions"]["minPasswordLength"] == 6


async def test_a_client_call_needs_a_project_key(web: httpx.AsyncClient, api_key: str) -> None:
    del api_key
    missing = await web.get("/v2/passwordPolicy")
    assert missing.status_code == 400 and message(missing).startswith("API_KEY_NOT_VALID")
    unknown = await web.get("/v2/passwordPolicy", params={"key": "AIzanope"})
    assert unknown.status_code == 400 and message(unknown).startswith("API_KEY_NOT_VALID")


async def test_an_admin_call_is_for_a_project_the_key_covers_and_that_is_set_up(
    web: httpx.AsyncClient, api_key: str, admin: dict[str, str]
) -> None:
    del api_key
    other = await web.post("/v1/projects/zz9/accounts:lookup", headers=admin, json={})
    assert other.status_code == 403 and message(other).startswith("PERMISSION_DENIED")
    not_set_up = await web.post("/v1/projects/p2/accounts:lookup", headers=admin, json={})
    assert not_set_up.status_code == 400
    assert message(not_set_up).startswith("CONFIGURATION_NOT_FOUND")


async def test_set_up_again_gives_back_the_same_key(
    web: httpx.AsyncClient, api_key: str, admin: dict[str, str]
) -> None:
    again = await web.post(
        f"/v2/projects/{PROJECT}/identityPlatform:initializeAuth", headers=admin, json={}
    )
    assert again.status_code == 200 and again.json()["apiKey"] == api_key
