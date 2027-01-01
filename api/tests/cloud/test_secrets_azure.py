"""The Key Vault secret calls: set, get, update, delete, list, versions, backup and restore, and the
deleted-secret calls. Keys and secrets are made here; no Azure account is called."""

import base64
import json
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from typing import Any
from urllib.parse import parse_qs, urlsplit

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy import update

from app.cloud import secret_store
from app.cloud.auth import box
from app.cloud.keys import make_azure
from app.cloud.secrets import azure_vault
from app.config import Settings
from app.models import CloudSecret

from .conftest import SECRET

VAULT_SCOPE = "https://vault.azure.net/.default"
API = {"api-version": "7.6"}
BACKUP = "azure-secret-backup"


@pytest.fixture
async def http(cloud: FastAPI) -> AsyncIterator[httpx.AsyncClient]:
    transport = httpx.ASGITransport(cloud)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        yield client


async def _key(cloud: FastAPI, settings: Settings, prefix: str | None) -> dict[str, str]:
    async with cloud.state.sessions.begin() as session:
        text = await make_azure(session, settings, prefix)
    return dict(line.split("=", 1) for line in text.splitlines())


@pytest.fixture
async def azure(cloud: FastAPI, cloud_settings: Settings) -> dict[str, str]:
    return await _key(cloud, cloud_settings, "")


async def _bearer(http: httpx.AsyncClient, key: dict[str, str]) -> dict[str, str]:
    response = await http.post(
        f"/{key['AZURE_TENANT_ID']}/oauth2/v2.0/token",
        data={
            "grant_type": "client_credentials",
            "client_id": key["AZURE_CLIENT_ID"],
            "client_secret": key["AZURE_CLIENT_SECRET"],
            "scope": VAULT_SCOPE,
        },
    )
    assert response.status_code == 200, response.text
    return {"authorization": f"Bearer {response.json()['access_token']}"}


@pytest.fixture
async def headers(http: httpx.AsyncClient, azure: dict[str, str]) -> dict[str, str]:
    return await _bearer(http, azure)


def long_name(size: int) -> str:
    return "a" * size


async def put(
    http: httpx.AsyncClient, headers: dict[str, str], name: str, body: object
) -> httpx.Response:
    return await http.put(f"/secrets/{name}", params=API, headers=headers, content=json.dumps(body))


async def refusal(response: httpx.Response, status: int, code: str) -> None:
    assert response.status_code == status, response.text
    assert response.json()["error"]["code"] == code


def backup_blob(payload: object, key: str = SECRET) -> str:
    plain = json.dumps(payload).encode()
    return base64.urlsafe_b64encode(box(key).encrypt(plain)).decode()


def entry(**changes: object) -> dict[str, Any]:
    settings = {
        "enabled": True,
        "nbf": None,
        "exp": None,
        "content_type": None,
        "tags": {},
        "updated": 1700000000,
    }
    base = {
        "name": "0" * 32,
        "number": 1,
        "created": 1700000000,
        "settings": settings,
        "value": "restored value",
    }
    return base | changes


def payload(**changes: object) -> dict[str, Any]:
    base: dict[str, Any] = {"kind": BACKUP, "name": "restored", "versions": [entry()]}
    return base | changes


async def test_set_get_and_versions_make_a_new_version_each_time(
    http: httpx.AsyncClient, headers: dict[str, str]
) -> None:
    first = await put(http, headers, "app-db", {"value": "one", "contentType": "text/plain"})
    assert first.status_code == 200
    body = first.json()
    assert body["value"] == "one"
    assert body["contentType"] == "text/plain"
    assert body["attributes"]["enabled"] is True
    assert body["id"].split("/secrets/")[1].startswith("app-db/")
    second = await put(http, headers, "app-db", {"value": "two", "tags": {"team": "ops"}})
    assert second.json()["tags"] == {"team": "ops"}

    latest = await http.get("/secrets/app-db", params=API, headers=headers)
    assert latest.json()["value"] == "two"
    trailing = await http.get("/secrets/app-db/", params=API, headers=headers)
    assert trailing.json()["value"] == "two"

    versions = await http.get("/secrets/app-db/versions", params=API, headers=headers)
    assert len(versions.json()["value"]) == 2
    assert all("value" not in item for item in versions.json()["value"])
    listed = await http.get("/secrets", params=API, headers=headers)
    assert [item["id"].split("/")[-1] for item in listed.json()["value"]] == ["app-db"]
    assert "value" not in listed.json()["value"][0]


async def test_a_version_is_read_by_its_id(
    http: httpx.AsyncClient, headers: dict[str, str]
) -> None:
    made = (await put(http, headers, "pick", {"value": "first"})).json()
    await put(http, headers, "pick", {"value": "second"})
    version = made["id"].rsplit("/", 1)[1]
    picked = await http.get(f"/secrets/pick/{version}", params=API, headers=headers)
    assert picked.json()["value"] == "first"
    missing = await http.get("/secrets/pick/" + "0" * 32, params=API, headers=headers)
    await refusal(missing, 404, "SecretNotFound")


async def test_update_changes_the_attributes_and_hides_a_disabled_value(
    http: httpx.AsyncClient, headers: dict[str, str]
) -> None:
    made = (await put(http, headers, "flag", {"value": "v", "attributes": {"nbf": 5}})).json()
    assert made["attributes"]["nbf"] == 5
    version = made["id"].rsplit("/", 1)[1]
    updated = await http.patch(
        f"/secrets/flag/{version}",
        params=API,
        headers=headers,
        content=json.dumps(
            {"attributes": {"enabled": False, "exp": None}, "contentType": None, "tags": {"a": "b"}}
        ),
    )
    assert updated.status_code == 200
    assert "value" not in updated.json()
    assert updated.json()["tags"] == {"a": "b"}
    blocked = await http.get("/secrets/flag", params=API, headers=headers)
    await refusal(blocked, 403, "Forbidden")
    reenabled = await http.patch(
        f"/secrets/flag/{version}",
        params=API,
        headers=headers,
        content=json.dumps({"attributes": {"enabled": True}}),
    )
    assert "value" not in reenabled.json()
    readable = await http.get("/secrets/flag", params=API, headers=headers)
    assert readable.json()["value"] == "v"
    # The client leaves the version empty to change the newest one.
    newest = await http.patch(
        "/secrets/flag/", params=API, headers=headers, content=json.dumps({"tags": {"c": "d"}})
    )
    assert newest.json()["tags"] == {"c": "d"}
    missing = await http.patch(
        "/secrets/flag/" + "1" * 32, params=API, headers=headers, content=b"{}"
    )
    await refusal(missing, 404, "SecretNotFound")


async def test_an_expired_secret_can_still_be_read_as_in_key_vault(
    http: httpx.AsyncClient, headers: dict[str, str]
) -> None:
    past = int((datetime.now(UTC) - timedelta(days=1)).timestamp())
    await put(http, headers, "old", {"value": "gone", "attributes": {"exp": past}})
    answer = await http.get("/secrets/old", params=API, headers=headers)
    assert answer.json()["value"] == "gone" and answer.json()["attributes"]["exp"] == past


async def test_delete_hides_the_secret_and_recover_brings_it_back(
    http: httpx.AsyncClient, headers: dict[str, str]
) -> None:
    await put(http, headers, "keep", {"value": "one"})
    deleted = await http.delete("/secrets/keep", params=API, headers=headers)
    assert deleted.status_code == 200
    assert deleted.json()["recoveryId"].endswith("/deletedsecrets/keep")
    assert "value" not in deleted.json()
    await refusal(
        await http.get("/secrets/keep", params=API, headers=headers), 404, "SecretNotFound"
    )
    assert (await http.get("/secrets", params=API, headers=headers)).json()["value"] == []
    shown = await http.get("/deletedsecrets/keep", params=API, headers=headers)
    assert shown.json()["scheduledPurgeDate"] > shown.json()["deletedDate"]
    listed = await http.get("/deletedsecrets", params=API, headers=headers)
    assert [item["id"].split("/")[-1] for item in listed.json()["value"]] == ["keep"]
    await refusal(
        await put(http, headers, "keep", {"value": "x"}), 409, "ObjectIsDeletedButRecoverable"
    )
    again = await http.delete("/secrets/keep", params=API, headers=headers)
    await refusal(again, 404, "SecretNotFound")

    recovered = await http.post("/deletedsecrets/keep/recover", params=API, headers=headers)
    assert "value" not in recovered.json()
    assert (await http.get("/secrets/keep", params=API, headers=headers)).json()["value"] == "one"
    await refusal(
        await http.post("/deletedsecrets/keep/recover", params=API, headers=headers),
        404,
        "SecretNotFound",
    )


async def test_purge_removes_the_secret_for_good(
    http: httpx.AsyncClient, headers: dict[str, str]
) -> None:
    await refusal(
        await http.delete("/deletedsecrets/none", params=API, headers=headers),
        404,
        "SecretNotFound",
    )
    await put(http, headers, "burn", {"value": "one"})
    await refusal(
        await http.delete("/deletedsecrets/burn", params=API, headers=headers),
        404,
        "SecretNotFound",
    )
    await http.delete("/secrets/burn", params=API, headers=headers)
    purged = await http.delete("/deletedsecrets/burn", params=API, headers=headers)
    assert purged.status_code == 204
    await refusal(
        await http.get("/deletedsecrets/burn", params=API, headers=headers), 404, "SecretNotFound"
    )
    fresh = await put(http, headers, "burn", {"value": "two"})
    assert fresh.json()["id"].split("/")[-2] == "burn"
    versions = await http.get("/secrets/burn/versions", params=API, headers=headers)
    assert len(versions.json()["value"]) == 1


async def test_a_deleted_secret_past_its_time_is_gone_before_the_loop_runs(
    http: httpx.AsyncClient, headers: dict[str, str], cloud: FastAPI
) -> None:
    await put(http, headers, "late", {"value": "one"})
    await http.delete("/secrets/late", params=API, headers=headers)
    async with cloud.state.sessions.begin() as session:
        await session.execute(
            update(CloudSecret)
            .where(CloudSecret.name == "late")
            .values(purge_at=datetime.now(UTC) - timedelta(seconds=1))
        )
    await refusal(
        await http.get("/deletedsecrets/late", params=API, headers=headers), 404, "SecretNotFound"
    )
    replaced = await put(http, headers, "late", {"value": "new"})
    assert replaced.status_code == 200


async def test_a_concurrent_set_that_loses_the_race_is_refused(
    http: httpx.AsyncClient, headers: dict[str, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    async def nothing(*_args: object) -> None:
        return None

    monkeypatch.setattr(secret_store, "lock", nothing)
    await refusal(await put(http, headers, "race", {"value": "x"}), 409, "Conflict")


async def test_backup_and_restore_bring_back_every_version(
    http: httpx.AsyncClient, headers: dict[str, str]
) -> None:
    await put(http, headers, "saved", {"value": "one"})
    await put(http, headers, "saved", {"value": "two", "tags": {"k": "v"}})
    backup = await http.post("/secrets/saved/backup", params=API, headers=headers)
    blob = backup.json()["value"]
    await http.delete("/secrets/saved", params=API, headers=headers)
    await http.delete("/deletedsecrets/saved", params=API, headers=headers)
    restored = await http.post(
        "/secrets/restore", params=API, headers=headers, content=json.dumps({"value": blob})
    )
    assert restored.status_code == 200
    assert "value" not in restored.json()
    assert (await http.get("/secrets/saved", params=API, headers=headers)).json()["value"] == "two"
    assert restored.json()["tags"] == {"k": "v"}
    versions = await http.get("/secrets/saved/versions", params=API, headers=headers)
    assert len(versions.json()["value"]) == 2
    again = await http.post(
        "/secrets/restore", params=API, headers=headers, content=json.dumps({"value": blob})
    )
    await refusal(again, 409, "Conflict")


async def test_a_backup_is_refused_when_a_version_cannot_be_read(
    http: httpx.AsyncClient, headers: dict[str, str]
) -> None:
    await put(http, headers, "locked", {"value": "x", "attributes": {"enabled": False}})
    await refusal(
        await http.post("/secrets/locked/backup", params=API, headers=headers), 403, "Forbidden"
    )
    await refusal(
        await http.post("/secrets/none/backup", params=API, headers=headers), 404, "SecretNotFound"
    )


async def test_a_backup_of_another_key_or_another_shape_is_refused(
    http: httpx.AsyncClient, headers: dict[str, str]
) -> None:
    async def restore(text: object) -> httpx.Response:
        return await http.post(
            "/secrets/restore", params=API, headers=headers, content=json.dumps({"value": text})
        )

    foreign = backup_blob(payload(), key="another-secret")
    for text in [foreign, "!!! not base64", 5, backup_blob([1, 2])]:
        await refusal(await restore(text), 400, "BadParameter")
    wrong_kind = backup_blob(payload() | {"kind": "other"})
    await refusal(await restore(wrong_kind), 400, "BadParameter")
    no_name = backup_blob(payload() | {"name": 3})
    await refusal(await restore(no_name), 400, "BadParameter")
    no_list = backup_blob(payload() | {"versions": "many"})
    await refusal(await restore(no_list), 400, "BadParameter")
    empty = backup_blob(payload(versions=[]))
    await refusal(await restore(empty), 400, "BadParameter")
    for broken in [
        "not a dict",
        entry(value=3),
        entry(number="1"),
        entry(created="now"),
        entry(settings="none"),
        entry(name=None),
    ]:
        await refusal(await restore(backup_blob(payload(versions=[broken]))), 400, "BadParameter")
    body = await http.post("/secrets/restore", params=API, headers=headers, content=b"[]")
    await refusal(body, 400, "BadParameter")
    missing = await http.post(
        "/secrets/restore", params=API, headers=headers, content=b'{"value": null}'
    )
    await refusal(missing, 400, "BadParameter")


async def test_a_restore_onto_a_deleted_name_is_refused(
    http: httpx.AsyncClient, headers: dict[str, str]
) -> None:
    await put(http, headers, "held", {"value": "x"})
    blob = (await http.post("/secrets/held/backup", params=API, headers=headers)).json()["value"]
    await http.delete("/secrets/held", params=API, headers=headers)
    response = await http.post(
        "/secrets/restore", params=API, headers=headers, content=json.dumps({"value": blob})
    )
    await refusal(response, 409, "ObjectIsDeletedButRecoverable")


async def test_a_restore_of_a_name_the_key_cannot_use_is_refused(
    http: httpx.AsyncClient, cloud: FastAPI, cloud_settings: Settings
) -> None:
    narrow = await _bearer(http, await _key(cloud, cloud_settings, "only-"))
    blob = backup_blob(payload(name="other"))
    response = await http.post(
        "/secrets/restore", params=API, headers=narrow, content=json.dumps({"value": blob})
    )
    await refusal(response, 403, "Forbidden")


async def test_lists_page_through_with_next_links(
    http: httpx.AsyncClient, headers: dict[str, str]
) -> None:
    for name in ["a1", "a2", "a3", "b1"]:
        await put(http, headers, name, {"value": name})
    seen: list[str] = []
    path = "/secrets?api-version=7.6&maxresults=2"
    while path:
        page = (await http.get(path, headers=headers)).json()
        seen += [item["id"].split("/")[-1] for item in page["value"]]
        link = page.get("nextLink")
        path = ""
        if link:
            parts = urlsplit(link)
            path = f"{parts.path}?{parts.query}"
    assert seen == ["a1", "a2", "a3", "b1"]

    versions_page = await http.get(
        "/secrets/a1/versions?api-version=7.6&maxresults=1", headers=headers
    )
    assert versions_page.json().get("nextLink") is None

    for value in ["two", "three"]:
        await put(http, headers, "a1", {"value": value})
    first = await http.get(
        "/secrets/a1/versions", params={"api-version": "7.6", "maxresults": "1"}, headers=headers
    )
    link = urlsplit(first.json()["nextLink"])
    second = await http.get(f"{link.path}?{link.query}", headers=headers)
    assert len(second.json()["value"]) == 1
    assert second.json().get("nextLink")


async def test_a_next_token_of_another_list_or_a_made_up_one_is_refused(
    http: httpx.AsyncClient, headers: dict[str, str]
) -> None:
    for name in ["c1", "c2"]:
        await put(http, headers, name, {"value": name})
    link = urlsplit(
        (
            await http.get(
                "/secrets", params={"api-version": "7.6", "maxresults": "1"}, headers=headers
            )
        ).json()["nextLink"]
    )
    token = parse_qs(link.query)["$skiptoken"][0]
    other = await http.get(
        "/deletedsecrets", params={"api-version": "7.6", "$skiptoken": token}, headers=headers
    )
    await refusal(other, 400, "BadParameter")
    made_up = await http.get(
        "/secrets", params={"api-version": "7.6", "$skiptoken": "nonsense"}, headers=headers
    )
    await refusal(made_up, 400, "BadParameter")


async def test_deleted_lists_page_through(http: httpx.AsyncClient, headers: dict[str, str]) -> None:
    for name in ["d1", "d2", "d3"]:
        await put(http, headers, name, {"value": name})
        await http.delete(f"/secrets/{name}", params=API, headers=headers)
    page = await http.get(
        "/deletedsecrets", params={"api-version": "7.6", "maxresults": "2"}, headers=headers
    )
    assert len(page.json()["value"]) == 2
    link = urlsplit(page.json()["nextLink"])
    rest = await http.get(f"{link.path}?{link.query}", headers=headers)
    assert [item["id"].split("/")[-1] for item in rest.json()["value"]] == ["d3"]
    assert "scheduledPurgeDate" in rest.json()["value"][0]


async def test_a_key_sees_and_uses_only_its_own_prefix(
    http: httpx.AsyncClient, cloud: FastAPI, cloud_settings: Settings, headers: dict[str, str]
) -> None:
    await put(http, headers, "app-one", {"value": "1"})
    await put(http, headers, "other", {"value": "2"})
    narrow = await _bearer(http, await _key(cloud, cloud_settings, "app-"))
    listed = await http.get("/secrets", params=API, headers=narrow)
    assert [item["id"].split("/")[-1] for item in listed.json()["value"]] == ["app-one"]
    await refusal(await http.get("/secrets/other", params=API, headers=narrow), 403, "Forbidden")
    await refusal(await put(http, narrow, "other", {"value": "x"}), 403, "Forbidden")
    await refusal(await http.delete("/secrets/other", params=API, headers=narrow), 403, "Forbidden")
    await refusal(
        await http.get("/secrets/other/versions", params=API, headers=narrow), 403, "Forbidden"
    )
    await refusal(
        await http.post("/secrets/other/backup", params=API, headers=narrow), 403, "Forbidden"
    )
    await refusal(
        await http.get("/deletedsecrets/other", params=API, headers=narrow), 403, "Forbidden"
    )
    await refusal(
        await http.delete("/deletedsecrets/other", params=API, headers=narrow), 403, "Forbidden"
    )
    await refusal(
        await http.post("/deletedsecrets/other/recover", params=API, headers=narrow),
        403,
        "Forbidden",
    )
    await refusal(
        await http.patch("/secrets/other/x", params=API, headers=narrow, content=b"{}"),
        403,
        "Forbidden",
    )


async def test_a_key_with_no_prefix_sees_nothing(
    http: httpx.AsyncClient, cloud: FastAPI, cloud_settings: Settings, headers: dict[str, str]
) -> None:
    await put(http, headers, "visible", {"value": "1"})
    nothing = await _bearer(http, await _key(cloud, cloud_settings, None))
    listed = await http.get("/secrets", params=API, headers=nothing)
    assert listed.json()["value"] == []
    deleted = await http.get("/deletedsecrets", params=API, headers=nothing)
    assert deleted.json()["value"] == []
    await refusal(await http.get("/secrets/visible", params=API, headers=nothing), 403, "Forbidden")


async def test_bad_names_queries_and_bodies_are_refused(
    http: httpx.AsyncClient, headers: dict[str, str]
) -> None:
    bad_names = ["bad_name", long_name(128), "nul%00char", "dot.name"]
    for name in bad_names:
        await refusal(await put(http, headers, name, {"value": "x"}), 400, "BadParameter")
    await refusal(await http.get("/secrets/", params=API, headers=headers), 400, "BadParameter")
    await refusal(
        await http.get("/secrets", params={"api-version": "1.0"}, headers=headers),
        400,
        "BadParameter",
    )
    await refusal(await http.get("/secrets", headers=headers), 400, "BadParameter")
    for size in ["0", "26", "x", ""]:
        await refusal(
            await http.get(
                "/secrets", params={"api-version": "7.6", "maxresults": size}, headers=headers
            ),
            400,
            "BadArgument",
        )
    bodies: list[bytes] = [
        b"not json",
        b"[]",
        b"{}",
        json.dumps({"value": 5}).encode(),
        json.dumps({"value": "x" * (25 * 1024 + 1)}).encode(),
        json.dumps({"value": "x\x00y"}).encode(),
        json.dumps({"value": "x", "attributes": []}).encode(),
        json.dumps({"value": "x", "attributes": {"enabled": "yes"}}).encode(),
        json.dumps({"value": "x", "attributes": {"nbf": True}}).encode(),
        json.dumps({"value": "x", "attributes": {"exp": -1}}).encode(),
        json.dumps({"value": "x", "attributes": {"nbf": "soon"}}).encode(),
        json.dumps({"value": "x", "contentType": long_name(256)}).encode(),
        json.dumps({"value": "x", "contentType": "a\x00b"}).encode(),
        json.dumps({"value": "x", "contentType": 4}).encode(),
        json.dumps({"value": "x", "tags": "team"}).encode(),
        json.dumps({"value": "x", "tags": {f"t{i}": "v" for i in range(16)}}).encode(),
        json.dumps({"value": "x", "tags": {"k": long_name(513)}}).encode(),
        json.dumps({"value": "x", "tags": {"k": 7}}).encode(),
        json.dumps({"value": "x", "tags": {"k\x00": "v"}}).encode(),
    ]
    for raw in bodies:
        response = await http.put("/secrets/checked", params=API, headers=headers, content=raw)
        await refusal(response, 400, "BadParameter")


async def test_the_key_vault_call_at_an_unknown_address_is_not_found(
    http: httpx.AsyncClient, headers: dict[str, str]
) -> None:
    await refusal(await http.get("/secrets/a/b/c", params=API, headers=headers), 404, "NotFound")
    await refusal(await http.post("/secrets/a", params=API, headers=headers), 404, "NotFound")
    await refusal(await http.put("/deletedsecrets/a", params=API, headers=headers), 404, "NotFound")


async def test_null_tags_and_attributes_are_read_as_none(
    http: httpx.AsyncClient, headers: dict[str, str]
) -> None:
    body = b'{"value": "y", "tags": null, "attributes": null}'
    ok = await http.put("/secrets/nulls", params=API, headers=headers, content=body)
    assert ok.status_code == 200
    assert ok.json()["tags"] == {}
    assert azure_vault.BACKUP_KIND == BACKUP
